# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rewrite legacy user emails only after a human approved the proposal (#18395, #17038).

The proposal (``user_management.legacy_email_audit``) lists user ids. This handler runs when an admin
approves it. It trusts nothing in the proposal but the ids: it scans the users again, keeps only the listed
ids whose stored email STILL differs from its normalised form and collides with no other row, and sets
``email`` on those rows and nothing else. A listed id that no longer qualifies is skipped, never forced.

On approval it also asks the SLM, through its narrow internal route, to rewrite the listed ``slm_ids``; the SLM
re-validates them itself. A failed SLM call is recorded and leaves the SLM rows untouched.

The paper trail comes first: a durable "intent" audit entry is committed before the first write, and no
committed entry means no write. Entries carry counts, never emails.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.legacy_email_scan import guarded_rewrite
from models.approval import Approval, ApprovalComment
from services.approval_execution import ActionRefused, note_not_done, register_post_approval_action, verified_decider
from services.audit.outcome import FAILED, SUCCESS, record_control_attempt, record_control_outcome
from services.audit.taxonomy import AuditAction
from services.kb_approved_delete import require_approved
from user_management.legacy_email_audit import ACTION, PROPOSED_BY, EmailScan, scan_legacy_emails
from user_management.models.user import User
from user_management.slm_legacy_emails import request_slm_rewrite

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from services.audit.taxonomy import AuditEvent

logger = get_logger(__name__)

#: The ``phase`` detail of an outcome row: which of the two writes it reports.
_BACKEND, _SLM = "backend", "slm"


class SlmRewriteIncomplete(RuntimeError):
    """The backend rows are committed and recorded but the SLM's part did not complete: the dispatch fails."""


def _listed_ids(approval: "Approval", key: str = "user_ids") -> list[uuid.UUID]:
    """The ids the proposal names under *key*; a malformed list refuses the whole action."""
    raw = (approval.context or {}).get(key) or []
    try:
        if not isinstance(raw, list):
            raise ValueError("not a list")
        return [uuid.UUID(str(item)) for item in raw]
    except ValueError as exc:
        raise ActionRefused(f"approval {approval.id} lists malformed {key}; the rewrite is refused") from exc


def _plan(listed: list[uuid.UUID], scan: EmailScan) -> dict[uuid.UUID, str]:
    """Listed ids that still differ and collide with nothing, mapped to the email they will be given."""
    return {i: scan.fixable[i] for i in listed if i in scan.fixable and i not in scan.collisions}


async def _record_attempt(approval: "Approval", counts: dict) -> "AuditEvent":
    """The durable ``attempted`` row, through the shared helper; no committed row means no write. Returns it."""
    attempt = await record_control_attempt(
        AuditAction.USER_EMAIL_NORMALIZE_REWRITE.value,
        user_id=approval.decided_by_user,
        resource="users",
        details={"approval_id": str(approval.id), "digest": (approval.context or {}).get("digest"), **counts},
    )
    if attempt is None:
        raise ActionRefused(f"approval {approval.id}: the audit entry could not be written; the rewrite is refused")
    return attempt


async def _write(session: "AsyncSession", plan: dict[uuid.UUID, str], scan: EmailScan) -> int:
    """Write each planned row only while it still holds the email the scan read; returns the rows really changed."""
    written = 0
    for user_id in plan:
        result = await session.execute(guarded_rewrite(User, user_id, scan))
        written += int(result.rowcount or 0)
    return written


async def _rewrite_backend(
    attempt: "AuditEvent", session: "AsyncSession", listed: list[uuid.UUID], counts: dict
) -> int:
    """Re-validate and write the backend rows; returns how many were rewritten.

    Any failure, a cancelled request included, rolls back and writes the attempt's ONE outcome (FAILED) before it
    propagates; the SLM is then never called.
    """
    try:
        scan = await scan_legacy_emails(session) if listed else EmailScan()
        plan = _plan(listed, scan)
        counts.update(rewrite=len(plan), skipped=len(listed) - len(plan))
        written = await _write(session, plan, scan)
        counts.update(rewrite=written, skipped=len(listed) - written)
        await session.commit()
    except BaseException as exc:
        try:
            await session.rollback()
        finally:  # the attempt is closed even when the rollback itself fails
            await record_control_outcome(attempt, FAILED, type(exc).__name__, {"phase": _BACKEND, **counts})
        raise
    return written


def _slm_failed(approval: "Approval", name: str) -> tuple[str, str, dict]:
    """``(failure, comment, details)`` for an SLM phase that did not complete, logged by class name only."""
    logger.error("approval %s: the SLM rewrite failed: %s", approval.id, name)
    note = (
        f" The SLM rewrite did not complete ({name}); its outcome could not be confirmed,"
        " so the SLM users may or may not have changed. Re-run the audit to see their state."
    )
    return name, note, {"phase": _SLM, "error": name}


async def _rewrite_slm(approval: "Approval", slm_ids: list[uuid.UUID]) -> tuple[str | None, str, dict]:
    """Ask the SLM to rewrite its listed ids, only now that a human approved; never swallowed.

    Returns ``(failure, comment, details)``: *failure* is the error class name or None, *details* is what the
    attempt's single outcome row records about this phase. Writes no audit row itself. A reply that is not a
    mapping is a failure, not an AttributeError.
    """
    if not slm_ids:
        return None, "", {}
    try:
        result = await request_slm_rewrite(slm_ids, approval.id)
    except Exception as exc:
        return _slm_failed(approval, type(exc).__name__)
    if not isinstance(result, dict):
        return _slm_failed(approval, "InvalidSlmResponse")
    if result.get("skipped"):
        note_not_done(approval)
    note = f" The SLM rewrote {result.get('rewritten')} and skipped {result.get('skipped')}."
    return None, note, {"slm_rewritten": result.get("rewritten")}


async def _close_attempt(attempt: "AuditEvent", counts: dict, failure: str | None, slm_details: dict) -> None:
    """The attempt's ONE terminal outcome: SUCCESS only when the backend wrote and the SLM part is ok or absent."""
    details = {**counts, **slm_details}
    await record_control_outcome(attempt, FAILED if failure else SUCCESS, failure, details)


async def _slm_phase(
    approval: "Approval", attempt: "AuditEvent", counts: dict, slm_ids: list[uuid.UUID]
) -> tuple[str | None, str]:
    """The SLM call and the attempt's closing outcome; a cancelled or crashed call still closes the attempt."""
    try:
        failure, note, details = await _rewrite_slm(approval, slm_ids)
    except BaseException as exc:
        await _close_attempt(attempt, counts, type(exc).__name__, {"phase": _SLM})
        raise
    await _close_attempt(attempt, counts, failure, details)
    return failure, note


async def _record_comment(approval: "Approval", session: "AsyncSession", body: str) -> None:
    """The approval comment; its commit failing is logged against the approval, then raised."""
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    try:
        await session.commit()
    except Exception:
        logger.error("approval %s: the rewrite is done but its comment could not be committed", approval.id)
        raise


async def execute_legacy_email_rewrite(approval: "Approval", session: "AsyncSession") -> None:
    """Rewrite the approved, still-qualifying users' email: intent entry, the writes, then the one outcome."""
    require_approved(approval, ACTION, "the rewrite")
    if verified_decider(approval) is None:
        raise ActionRefused(f"approval {approval.id} has no verified decider; the rewrite is refused")
    listed, slm_ids = _listed_ids(approval), _listed_ids(approval, "slm_ids")
    if not listed and not slm_ids:
        raise ActionRefused(f"approval {approval.id} lists no user ids; the rewrite is refused")
    counts = {"listed": len(listed), "slm_listed": len(slm_ids)}
    attempt = await _record_attempt(approval, counts)
    rewritten = await _rewrite_backend(attempt, session, listed, counts)
    failure, slm_note = await _slm_phase(approval, attempt, counts, slm_ids)
    if counts["skipped"]:
        note_not_done(approval)
    body = f"Rewrote {rewritten} user email(s); skipped {counts['skipped']} that no longer qualified.{slm_note}"
    await _record_comment(approval, session, body)
    if failure:
        logger.error("approval %s: backend users done, SLM outcome unconfirmed", approval.id)
        raise SlmRewriteIncomplete(
            f"approval {approval.id}: the backend rewrite is committed, the SLM's is unconfirmed"
        )


def register_legacy_email_rewrite_action() -> None:
    """Idempotent: re-registering replaces the same key with an equal handler."""
    register_post_approval_action(
        ACTION, execute_legacy_email_rewrite, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = ["execute_legacy_email_rewrite", "register_legacy_email_rewrite_action"]
