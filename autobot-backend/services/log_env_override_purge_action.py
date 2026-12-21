# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Executes an APPROVED proposal to drop the log lines that captured env-override values (#23456, #23427, #17038).

The proposal (``api/admin_log_env_override_purge.py``) is an ordinary approval gate::

    {"action": "log_env_override_purge", "files": [{"name": "...", "matches": N}], "total_matches": N,
     "out_of_scope": ["..."], "rotation": "manual"}

Names and counts only, never a path or a line. At execution the logs directory is scanned again and the payload's
``files`` are ignored, so an approval purges only what the matcher finds in the allowed set: ROTATED
``*.log.N`` files only, never a live ``*.log`` (several workers hold it open; see
``log_env_override_scan``). This handler is the ONLY caller of the purge, and it refuses unless the approval route
supplied a verified approving administrator and the
approval is APPROVED: no approval, no rewrite. One durable audit pair (attempt, then outcome) is written per
execution: file names, counts, approver, time; never line content. Rotating the exposed credential is a manual human
step that this action neither performs nor tracks; ``*.gz`` and ``backup/`` copies are #23494.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from models.approval import ApprovalComment, ApprovalStatus
from services.approval_execution import ActionRefused, register_post_approval_action, verified_decider
from services.approval_four_eyes import is_self_approval
from services.audit.outcome import (
    FAILED,
    OUTCOME_MISSING_MARKER,
    SUCCESS,
    record_control_attempt,
    record_control_outcome,
)
from services.log_env_override_scan import PurgeReport, purge_all

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "log_env_override_purge"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.admin_log_env_override_purge"
OPERATION = "log_purge.env_override.execute"
PROPOSED_OPERATION = "log_purge.env_override.proposed"
RESOURCE = "logs_dir"
#: The failure recorded when the worker task was cancelled and nothing says the thread has stopped.
OUTCOME_UNKNOWN = "outcome unknown: worker may still be running"
ROTATION_NOTE = "Credential rotation is a manual step and is NOT done by this action."


def _summary(report: PurgeReport, self_approval: bool = False) -> str:
    total = sum(f.matches for f in report.files)
    parts = ", ".join(f"{f.name}: {f.matches}" for f in report.files) or "no matching lines"
    tail = f"; FAILED files: {', '.join(report.failed)}" if report.failed else ""
    tail += f"; skipped: {', '.join(report.skipped)}" if report.skipped else ""
    tail += f"; stale temp files removed: {', '.join(report.swept)}" if report.swept else ""
    tail += f"; notes: {'; '.join(report.notes)}" if report.notes else ""
    note = " Self-approved by the only admin." if self_approval else ""
    return f"Log purge dropped {total} line(s) ({parts}){tail}.{note} {ROTATION_NOTE}"


def _details(report: PurgeReport, approval_id: str, approver: str, self_approval: bool) -> dict:
    return {
        "approval_id": approval_id,
        "approver": approver,
        "self_approval": self_approval,
        "executed_at": datetime.now(timezone.utc).isoformat(),
        "files": [{"name": f.name, "dropped": f.matches} for f in report.files],
        "total_dropped": sum(f.matches for f in report.files),
        "failed": report.failed,
        "skipped": report.skipped,
        "notes": report.notes,
        "swept": report.swept,
        "rotation": "manual, not performed",
    }


async def _comment(session: "AsyncSession", approval: "Approval", body: str) -> None:
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


def _require_approved(approval: "Approval") -> str:
    """The verified approver id; refuses (raises) unless a human approved this approval through the route."""
    decider = verified_decider(approval)
    if decider is None or approval.status != ApprovalStatus.APPROVED.value:
        raise ActionRefused(f"approval {approval.id} is not an approved decision; nothing was rewritten")
    return str(decider)


async def _review(approval: "Approval", session: "AsyncSession") -> bool:
    """The four-eyes check, run before the decision commits and again before the purge: a second admin must
    decide unless the proposer is the only admin (True flags that self-approval)."""
    return await is_self_approval(approval, session, what="the log purge")


async def _record_outcome(attempt, outcome: str, failure: str | None = None, details: dict | None = None) -> None:
    """Write the outcome row so that a cancellation cannot leave an attempt-only row: the write is a task awaited
    to its end even if this coroutine is cancelled (the cancellation is re-raised after). A failure of ANY kind,
    BaseException included, is logged under ``OUTCOME_MISSING_MARKER``."""
    task = asyncio.ensure_future(record_control_outcome(attempt, outcome, failure, details))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except BaseException:  # noqa: BLE001 -- inspected below
            break
    exc = None if task.cancelled() else task.exception()
    if exc is not None:
        logger.error(
            "%s attempt_id=%s control=%s: the outcome write raised %s",
            OUTCOME_MISSING_MARKER,
            getattr(attempt, "id", None),
            OPERATION,
            type(exc).__name__,
        )
    if cancelled:
        raise asyncio.CancelledError
    if exc is not None and not isinstance(exc, Exception):
        raise exc


async def _record_real_outcome(attempt, task: "asyncio.Future", approval_id: str, approver: str, self_ap: bool) -> None:
    """After a cancellation: wait for the purge worker thread to really finish (it cannot be stopped), however many
    more times this coroutine is cancelled, then record what it did. The caller re-raises the cancellation."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            pass  # cancelled again: keep waiting, the real outcome is still owed
        except BaseException:  # noqa: BLE001 -- the worker failed; recorded below
            break
    base = {"approval_id": approval_id}
    exc = None if task.cancelled() else task.exception()
    if task.cancelled():  # the task, not the thread, was cancelled (e.g. loop shutdown): the thread may still run
        await _record_outcome(attempt, FAILED, OUTCOME_UNKNOWN, base)
    elif exc is not None:
        await _record_outcome(attempt, FAILED, type(exc).__name__, base)
    else:
        report = task.result()
        outcome, failure = (SUCCESS, None) if not report.failed else (FAILED, "partial")
        await _record_outcome(attempt, outcome, failure, _details(report, approval_id, approver, self_ap))


async def _run_purge(attempt, approval_id: str, approver: str, self_ap: bool) -> PurgeReport:
    """Purge in a worker thread; whatever ends it (an error, a cancellation) gets its outcome row first."""
    task = asyncio.ensure_future(asyncio.to_thread(purge_all))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await _record_real_outcome(attempt, task, approval_id, approver, self_ap)
        raise
    except Exception as exc:
        await _record_outcome(attempt, FAILED, type(exc).__name__, {"approval_id": approval_id})
        raise


async def execute_log_env_override_purge(approval: "Approval", session: "AsyncSession") -> None:
    """Purge the old-shape lines from the backend's rotated log files, audit it, and say rotation is manual."""
    approver = _require_approved(approval)
    self_approval = await _review(approval, session)
    approval_id = str(approval.id)  # copied out: plain values only below
    attempt = await record_control_attempt(
        OPERATION, user_id=approver, resource=RESOURCE, details={"approval_id": approval_id}
    )
    if attempt is None:
        raise RuntimeError("the attempt audit row could not be written; nothing was rewritten")
    report = await _run_purge(attempt, approval_id, approver, self_approval)
    ok = not report.failed
    outcome, failure = (SUCCESS, None) if ok else (FAILED, "partial")
    await _record_outcome(attempt, outcome, failure, _details(report, approval_id, approver, self_approval))
    await _comment(session, approval, _summary(report, self_approval))
    if not ok:
        raise RuntimeError("some log files could not be purged; see the approval comment")


def register_log_env_override_purge_action() -> None:
    """Idempotent. Server-only and admin-only: the proposal is the proposer's to build, never a caller's."""
    register_post_approval_action(
        ACTION,
        execute_log_env_override_purge,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
        review=_review,
    )


__all__ = ["ACTION", "PROPOSED_BY", "execute_log_env_override_purge", "register_log_env_override_purge_action"]
