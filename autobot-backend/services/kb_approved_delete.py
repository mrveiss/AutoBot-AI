# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one executor skeleton behind every approved knowledge delete (#21383, #17038).

``services.kb_wipe_action``, ``services.claude_md_reindex_action`` and ``services.kb_collection_delete_action`` each
delete knowledge-base data only after a human approved a proposal. They share what is the same in all three and
keep only what differs (the scope check, the delete itself, the detail fields):

* :func:`require_approved` -- the approval is an approved proposal of this action;
* :func:`pending_approval` -- the pending proposal of an action, optionally narrowed to one scope, or also one that
  was sent back for a revision;
* :func:`the_only_proposer` -- before that question, so that two requests at the same moment raise one proposal;
* :func:`no_proposal_while` -- the same lock held while an approved action runs;
* :func:`write_audit` -- one durable entry, resource ``knowledge_base``;
* :func:`refuse_more_than_approved` -- delete nothing when more is in scope now than the approver saw;
* :func:`run_audited_delete` -- the paper trail around a delete, through ``services.audit.outcome`` (#22130): the
  durable *intent* entry first (no committed entry means nothing is deleted), then the delete, then the *completion*
  entry, or a *failure* entry that never replaces the delete's own error; each links to the intent by ``attempt_id``.

The callers pass an ``audit`` callable ``(result, details) -> bool`` of their own for the rows no attempt precedes (a
refusal), which looks ``audit_log`` up in their own module, so each action keeps its own action name and detail
shape. ``run_audited_delete`` takes the action and a ``details`` shaper instead.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, text

from autobot_shared.logging_manager import get_logger
from models.approval import Approval, ApprovalStatus
from services.approval_execution import ActionRefused
from services.audit.outcome import FAILED, SUCCESS, record_control_attempt, record_control_outcome
from services.audit.taxonomy import AuditAction
from services.audit_logger import AuditResult
from utils.leased_chroma import approved_delete_leases

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

#: ``(result, details) -> committed`` -- one durable entry for one approval.
Audit = Callable[[AuditResult, dict], Awaitable[bool]]


def require_approved(approval: "Approval", action: str, what: str) -> None:
    """Refuse an approval that is not an approved proposal of *action*."""
    if (approval.context or {}).get("action") != action or approval.status != ApprovalStatus.APPROVED.value:
        raise ActionRefused(f"approval {approval.id} is not an approved {action} proposal; {what} is refused")


async def pending_approval(
    session: "AsyncSession",
    action: str,
    same_scope: Callable[[dict], bool] | None = None,
    *,
    or_sent_back: bool = False,
) -> "Approval | None":
    """The pending proposal of *action* (row-locked); with *same_scope*, the first one it accepts.

    With *or_sent_back*, one that was sent back for a revision counts too: it can still be approved, and a resubmit
    makes it pending again. It is for a caller that refuses a second proposal. A caller that reuses the pending one
    must not ask for it: refreshing its plan would not put it back before the approver.
    """
    undecided = [ApprovalStatus.PENDING.value] + ([ApprovalStatus.REVISION_REQUESTED.value] if or_sent_back else [])
    query = (
        select(Approval)
        .where(Approval.status.in_(undecided), Approval.context["action"].astext == action)
        .with_for_update()
    )
    scalars = (await session.execute(query)).scalars()
    if same_scope is None:
        return scalars.first()
    return next((a for a in scalars.all() if same_scope(a.context or {})), None)


async def the_only_proposer(session: "AsyncSession", name: str) -> None:
    """Wait until no other transaction proposes under *name*, and keep the others waiting until this one ends.

    Without it, two requests at the same moment both see no pending proposal and both raise one. *name* is the
    action, or the action with its scope.
    """
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:name))").bindparams(name=name))


@asynccontextmanager
async def no_proposal_while(name: str) -> AsyncIterator[None]:
    """Hold the proposers' lock of *name* for the block, so none raises a request while an approved one runs.

    The lock ends with its own transaction, also when the process dies.
    """
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as db:
        await the_only_proposer(db, name)
        yield


async def write_audit(
    audit_fn: Callable[..., Awaitable[bool]],
    action: AuditAction,
    approval: "Approval",
    result: AuditResult,
    details: dict,
) -> bool:
    """Whether the durable entry was committed. *audit_fn* is the caller module's own ``audit_log``."""
    return await audit_fn(
        action.value,
        result=result,
        user_id=approval.decided_by_user,
        resource="knowledge_base",
        durable=True,
        details=details,
    )


async def audit_failure(audit: Audit, approval: "Approval", details: dict, label: str, log: Any = logger) -> None:
    """Record the failed outcome. Never raises, so the delete's own error stays the one that propagates.

    A lost entry (not written, or raising) is logged ONCE on *log* (the action's own logger) at ERROR, naming the
    approval id and the reason as a type only, never the audit error's message; a raising audit adds its traceback.
    """
    outcome, raised = "returned False", False
    try:
        if await audit("failed", details):
            return
    except Exception as audit_exc:  # noqa: BLE001 -- logged below; it must not replace the original error
        outcome, raised = type(audit_exc).__name__, True
    log.error(
        "%s: the failure audit entry for approval %s was not written (%s)", label, approval.id, outcome, exc_info=raised
    )


def more_than_approved(approval: "Approval", found: int, count_key: str) -> bool:
    """Whether more is in scope now than the approver saw; a count that was never recorded counts as more."""
    approved = ((approval.context or {}).get("plan") or {}).get(count_key)
    return not (isinstance(approved, int) and not isinstance(approved, bool) and found <= approved)


async def refuse_more_than_approved(
    audit: Audit,
    approval: "Approval",
    found: int,
    *,
    count_key: str,
    unit: str,
    refused_details: Callable[[Any, int], dict],
) -> None:
    """Delete nothing when more is in scope now than the approver saw; fewer is fine (some may be gone already)."""
    if not more_than_approved(approval, found, count_key):
        return
    approved = ((approval.context or {}).get("plan") or {}).get(count_key)
    await audit("failed", {**refused_details(approved, found), "phase": "refused"})
    raise ActionRefused(
        f"approval {approval.id} approved {approved} {unit} but {found} are in scope now; nothing was deleted. "
        "Re-propose."
    )


async def run_audited_delete(
    approval: "Approval",
    action: AuditAction,
    *,
    what: str,
    intent: dict,
    delete: Callable[[], Awaitable[Any]],
    failure: Callable[[BaseException], dict],
    completion: Callable[[Any], dict],
    details: Callable[[dict], dict] = lambda fields: fields,
    cancelled: Callable[[BaseException], dict] | None = None,
    collections: Sequence[str] = (),
) -> Any:
    """Intent entry, then the delete, then the outcome entry; returns what *delete* returned.

    *details* turns one row's fields into its full details (the decision fields the action adds to every row).
    *cancelled*, when given, makes a cancelled delete leave a ``failed`` outcome linked to the attempt (#22410).
    *collections* are the Chroma collections the delete touches: their delete lease is held around it, and a
    refused lease or a failed vector delete is audited as a failure, never as success (#21945).
    """
    attempt = await _open_attempt(approval, action, details({**intent, "phase": "intent"}))
    try:
        with approved_delete_leases(collections):
            done = await delete()
    except Exception as exc:
        await record_control_outcome(attempt, FAILED, type(exc).__name__, details({**failure(exc), "phase": "failure"}))
        raise
    except asyncio.CancelledError as exc:
        await _record_cancelled(attempt, approval, exc, cancelled, details)
        raise
    if not await record_control_outcome(attempt, SUCCESS, details=details({**completion(done), "phase": "completion"})):
        raise RuntimeError(f"{what} for approval {approval.id} ran but its audit record could not be written")
    return done


async def _open_attempt(approval: "Approval", action: AuditAction, fields: dict) -> Any:
    """Write the intent entry; refuses the delete when it cannot be written."""
    attempt = await record_control_attempt(
        action.value, user_id=approval.decided_by_user, resource="knowledge_base", details=fields
    )
    if attempt is None:
        raise RuntimeError(f"the audit entry for approval {approval.id} could not be written; nothing was deleted")
    return attempt


async def _record_cancelled(
    attempt: Any,
    approval: "Approval",
    exc: BaseException,
    cancelled: Callable[[BaseException], dict] | None,
    details: Callable[[dict], dict],
) -> None:
    """Write the cancelled delete's ``failed`` outcome, linked to *attempt*, when *cancelled* is given.

    Shielded so a second cancellation cannot drop the write, and fully guarded (the details are built inside it too)
    so nothing here can replace the original CancelledError, which the caller always re-raises."""
    if cancelled is None:
        return
    try:
        fields = details(cancelled(exc))
        await asyncio.shield(record_control_outcome(attempt, FAILED, type(exc).__name__, fields))
    except asyncio.CancelledError:
        logger.warning("cancelled again while writing the outcome for approval %s", approval.id)
    except Exception as err:  # noqa: BLE001 - must never replace the CancelledError
        logger.warning("cancelled outcome for approval %s not written (%s: %r)", approval.id, type(err).__name__, err)
