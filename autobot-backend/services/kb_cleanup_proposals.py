# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared plumbing for knowledge-base cleanups that stored data may only receive after a human approves (#17038).

A cleanup is never an admin-gated action. The route PROPOSES it as an approval-gate request
(``destructive_action``) and the registered post-approval handler performs it afterwards, so an agent or a
route that deletes or rewrites stored data without that decision cannot be written with these helpers. Each
proposer module creates its approval with ``create_approval`` or :func:`create_proposal_or_none` (the registry
guard checks it does); what is shared here is what every such proposal and every handler outcome has in common.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Awaitable, Callable, NoReturn, TypeVar

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import require_audit_actor_id
from models.approval import Approval, ApprovalComment, ApprovalStatus, ApprovalType
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from services.approval_gate_service import ApprovalGateService

logger = get_logger(__name__)

_Filed = TypeVar("_Filed")

_NOT_RECORDED = "The proposal could not be audit-logged, so it was not created"


def cleanup_proposal(
    current_user: dict, *, title: str, description: str, context: dict[str, Any], approval_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Keyword arguments for ``ApprovalGateService.create_approval``: a PENDING destructive-action request."""
    return {
        "title": title,
        "approval_type": ApprovalType.DESTRUCTIVE_ACTION.value,
        "description": description,
        "requested_by_agent": require_audit_actor_id(current_user),
        "context": context,
        **({"approval_id": approval_id} if approval_id else {}),
    }


async def find_pending_proposal(service: "ApprovalGateService", action: str, key: str, value: str) -> "Approval | None":
    """The still-pending proposal of *action* for the same target (context[key] == value), if any."""
    found = await service.list_approvals(
        status=ApprovalStatus.PENDING.value,
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        extra_where=(Approval.context["action"].astext == action, Approval.context[key].astext == value),
        limit=1,
    )
    return found[0] if found else None


async def create_proposal_once(
    service: "ApprovalGateService",
    action: str,
    key: str,
    value: str,
    create: Callable[[uuid.UUID], Awaitable["Approval"]],
    *,
    current_user: dict,
    resource: str,
) -> "Approval":
    """The pending proposal for the target, creating it with ``create(approval_id)`` when none is open.

    The read-then-create can race; the partial unique index per action (``uq_approvals_pending_*``, #20992)
    makes the loser's insert fail. The audit store commits on its own (it does not share the approval's
    transaction), so the loser's creation row cannot be rolled back with its insert: the loser instead leaves a
    ``proposal_lost_race`` row naming both ids, and returns the winner's proposal (#17038).
    """
    if (existing := await find_pending_proposal(service, action, key, value)) is not None:
        return existing
    approval_id = uuid.uuid4()
    try:
        return await create(approval_id)
    except IntegrityError:  # a concurrent request created it first
        await service.session.rollback()
        if (winner := await find_pending_proposal(service, action, key, value)) is None:
            raise
        await _record_lost_race(approval_id, winner.id, current_user, resource)
        return winner


async def _record_lost_race(lost_id: uuid.UUID, winner_id: uuid.UUID, current_user: dict, resource: str) -> None:
    """Durable row saying the creation row naming *lost_id* never became an approval; *winner_id* did."""
    actor = require_audit_actor_id(current_user)  # outside the try: no identity is a 401, not a swallowed error
    try:
        written = await audit_log(
            AuditAction.CLEANUP_PROPOSAL_LOST_RACE,
            result="success",
            user_id=actor,
            resource=resource,
            details={"approval_id": str(lost_id), "winner_approval_id": str(winner_id)},
            durable=True,
        )
    except Exception:
        logger.exception("Cleanup proposal %s: the lost-race audit write raised", lost_id)
        written = False
    if not written:
        logger.error("Cleanup proposal %s lost the race to %s and could not be annotated", lost_id, winner_id)


async def record_cleanup_proposed(approval_id: uuid.UUID, current_user: dict, *, operation: str, resource: str) -> None:
    """The durable audit row for a proposal, written BEFORE the approval exists (#17038).

    No row means no proposal: a failed or refused write is a 503 and nothing is created.
    """
    actor = require_audit_actor_id(current_user)  # the canonical id, never the mutable username; 401 if none
    try:
        written = await audit_log(
            operation,
            result="success",
            user_id=actor,
            resource=resource,
            details={"approval_id": str(approval_id)},
            durable=True,
        )
    except Exception:
        logger.exception("Cleanup proposal %s: the audit write raised", approval_id)
        written = False
    if not written:
        logger.error("Cleanup proposal %s for %s: not audit-logged, so not created", approval_id, resource)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _NOT_RECORDED)


async def record_cleanup_refused(approval: "Approval", *, operation: str, resource: str) -> None:
    """The durable audit row of a proposal that ended without a yes; raises when it was not written."""
    written = await audit_log(
        operation,
        result="denied",
        user_id=approval.decided_by_user,
        resource=resource,
        details={"approval_id": str(approval.id), "decision": approval.status},
        durable=True,
    )
    if not written:
        raise RuntimeError(f"the audit entry for the refusal of approval {approval.id} was not written")


def require_context(approval: "Approval", *keys: str) -> list[Any]:
    """The named context values; raises when one is missing so the dispatcher records the failure (#17141)."""
    context = approval.context or {}
    values = [context.get(key) for key in keys]
    if not all(values):
        raise ValueError(f"approval {approval.id} is missing {', '.join(keys)} in its action context")
    return values


async def record_cleanup_outcome(
    approval: "Approval",
    session: "AsyncSession",
    *,
    operation: str,
    done: bool,
    resource: str,
    summary: str,
    reason: str | None,
    partial: bool = False,
) -> None:
    """Leave the outcome (done, partial or not, and why) as a comment on the approval and as a durable audit entry.

    ``partial``: some of the work was done before it stopped; never worded as zero work, and never ``done``.
    """
    verb = "PARTIALLY done (some rows deleted, the rest remain)" if partial else "done" if done else "did NOT run"
    body = f"{summary} {verb} for {resource}"
    session.add(
        ApprovalComment(
            approval_id=approval.id,
            author="system",
            author_type="system",
            body=f"{body} ({reason})" if reason else body,
        )
    )
    await session.commit()
    await _audit_outcome(approval, session, operation, done, resource, reason)


async def _audit_outcome(
    approval: "Approval", session: "AsyncSession", operation: str, done: bool, resource: str, reason: str | None
) -> None:
    """Write the outcome audit row; a failure is logged and shown on the approval, never silent."""
    try:
        written = await audit_log(
            operation,
            result="success" if done else "failed",
            user_id=approval.decided_by_user,
            resource=resource,
            details={"approval_id": str(approval.id), "reason": reason},
            durable=True,
        )
    except Exception:
        logger.exception("Cleanup outcome %s: the audit write raised", approval.id)
        written = False
    if written:
        return
    logger.error("Cleanup outcome for approval %s (%s) was NOT audit-logged", approval.id, resource)
    await report_missing_outcome(approval, session, resource)


async def report_missing_outcome(approval: "Approval", session: "AsyncSession", resource: str) -> None:
    """Say on the approval that the audit entry for its outcome is missing."""
    session.add(
        ApprovalComment(
            approval_id=approval.id,
            author="system",
            author_type="system",
            body=f"WARNING: the audit entry for this outcome ({resource}) could not be written",
        )
    )
    await session.commit()


# --- the proposal skeleton the per-action ``*_proposals`` modules share (#23552) ---------------------------------

#: Proposal states that keep a target from being proposed again: a denial is a person's decision and stands.
BLOCKING_STATUSES = (
    ApprovalStatus.PENDING.value,
    ApprovalStatus.REJECTED.value,
    ApprovalStatus.REVISION_REQUESTED.value,
)


def bounded_title(title: str) -> str:
    """*title* cut to ``Approval.title``'s length with an ellipsis; the full text belongs in the description."""
    limit = Approval.title.type.length
    return title if len(title) <= limit else title[: limit - 1] + "\u2026"


async def standing_contexts(
    db: "AsyncSession",
    requested_by: str,
    action: str,
    *,
    prefix: bool = False,
    statuses: tuple[str, ...] = BLOCKING_STATUSES,
) -> list[dict[str, Any]]:
    """Contexts of *action*'s destructive-action proposals by *requested_by* (or that prefix) in *statuses*.

    Plain columns only (the context filter is applied here), so it runs on any SQL dialect.
    """
    column = Approval.requested_by_agent
    agent = column.like(f"{requested_by}%") if prefix else column == requested_by
    query = select(Approval.context).where(
        Approval.approval_type == ApprovalType.DESTRUCTIVE_ACTION.value, agent, Approval.status.in_(statuses)
    )
    return [c for c in (await db.execute(query)).scalars().all() if c and c.get("action") == action]


async def proposed_values(db: "AsyncSession", requested_by: str, action: str, key: str) -> set[str]:
    """The ``context[key]`` of every standing proposal of *action*: the targets that must not be proposed again."""
    return {str(c[key]) for c in await standing_contexts(db, requested_by, action) if c.get(key)}


_UNIQUE_SQLSTATE = "23505"


def _is_unique_violation(exc: IntegrityError) -> bool:
    """True for a unique-constraint failure: the SQLSTATE on the driver error or its cause, else its wording."""
    orig = exc.orig
    for err in (orig, getattr(orig, "__cause__", None)):
        if getattr(err, "sqlstate", None) == _UNIQUE_SQLSTATE:
            return True
    return "unique" in str(orig).lower() or "duplicate key" in str(orig).lower()


async def create_proposal_or_none(
    db: "AsyncSession",
    service: "ApprovalGateService",
    *,
    requested_by: str | None,
    title: str,
    description: str,
    context: dict[str, Any],
    approval_id: uuid.UUID | None = None,
    approval_type: str = ApprovalType.DESTRUCTIVE_ACTION.value,
    company_id: uuid.UUID | None = None,
) -> "Approval | None":
    """Create a PENDING proposal, or ``None`` when a concurrent one won the unique index.

    It is a destructive action unless *approval_type* says otherwise. The read-then-create can race; the partial
    unique index of the action (``uq_approvals_pending_*``) makes the
    loser's insert fail, which is read as "already proposed" after the session is rolled back.
    ``create_approval`` commits *db* (no savepoint can isolate it): call with no uncommitted work on *db*.
    *approval_id* is for a proposal whose durable audit row, written first, names it already.
    """
    optional: dict[str, Any] = {"approval_id": approval_id, "company_id": company_id}
    try:
        return await service.create_approval(
            title=bounded_title(title),
            approval_type=approval_type,
            description=description,
            requested_by_agent=requested_by,
            context=context,
            **{name: value for name, value in optional.items() if value},
        )
    except IntegrityError as exc:
        await db.rollback()
        if not _is_unique_violation(exc):
            raise  # a foreign-key, not-null or check failure is a defect, not "already proposed"
        logger.info("Cleanup proposal %s already pending (raised concurrently)", context.get("action"))
        return None


async def flushed_proposal_or_none(db: "AsyncSession", creating: Awaitable[_Filed], what: str) -> "_Filed | None":
    """As :func:`create_proposal_or_none`, for a *creating* call that only flushes: the caller owns the transaction.

    A savepoint is rolled back when the unique index refuses the row, so the caller's other changes stay.
    """
    try:
        async with db.begin_nested():
            return await creating
    except IntegrityError as exc:
        if not _is_unique_violation(exc):
            raise
        logger.info("Proposal %s already pending (raised concurrently)", what)
        return None


async def refuse_duplicate_pending(db: "AsyncSession", exc: IntegrityError) -> NoReturn:
    """For a create or a write back to PENDING that hit a one-pending index: 409 after a rollback, else re-raise."""
    await db.rollback()
    if not _is_unique_violation(exc):
        raise exc
    raise HTTPException(status.HTTP_409_CONFLICT, "Another pending proposal already covers this target") from None


async def propose_logged(proposal: Awaitable[Any], what: str, kept: str) -> Any:
    """Await *proposal* for a caller that must not fail on it: a failure is logged at error, *kept* stays."""
    try:
        return await proposal
    except Exception as exc:
        logger.error("Could not raise %s (%s kept): %s", what, kept, exc)
        return None
