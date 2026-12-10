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
from services.approval_execution import ActionRefused, register_post_approval_action, verified_decider
from services.audit.outcome import record_control_attempt
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log
from services.kb_approved_delete import require_approved
from user_management.legacy_email_audit import ACTION, PROPOSED_BY, EmailScan, scan_legacy_emails
from user_management.models.user import User
from user_management.slm_legacy_emails import request_slm_rewrite

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)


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


async def _audit(approval: "Approval", result: str, **details: object) -> bool:
    """Whether the durable entry was committed. Counts and ids only; never an email."""
    return await audit_log(
        AuditAction.USER_EMAIL_NORMALIZE_REWRITE.value,
        result=result,
        user_id=approval.decided_by_user,
        resource="users",
        durable=True,
        details={"approval_id": str(approval.id), "digest": (approval.context or {}).get("digest"), **details},
    )


async def _record_attempt(approval: "Approval", counts: dict) -> None:
    """The durable ``attempted`` row, through the shared helper; no committed row means no write."""
    attempt = await record_control_attempt(
        AuditAction.USER_EMAIL_NORMALIZE_REWRITE.value,
        user_id=approval.decided_by_user,
        resource="users",
        details={"approval_id": str(approval.id), "digest": (approval.context or {}).get("digest"), **counts},
    )
    if attempt is None:
        raise ActionRefused(f"approval {approval.id}: the audit entry could not be written; the rewrite is refused")


async def _write(session: "AsyncSession", plan: dict[uuid.UUID, str], scan: EmailScan) -> int:
    """Write each planned row only while it still holds the email the scan read; returns the rows really changed."""
    written = 0
    for user_id in plan:
        result = await session.execute(guarded_rewrite(User, user_id, scan))
        written += int(result.rowcount or 0)
    return written


async def _rewrite_backend(approval: "Approval", session: "AsyncSession", listed: list[uuid.UUID], counts: dict) -> int:
    """Re-validate and write the backend rows (intent entry first); returns how many were rewritten."""
    scan = await scan_legacy_emails(session) if listed else EmailScan()
    plan = _plan(listed, scan)
    counts.update(rewrite=len(plan), skipped=len(listed) - len(plan))
    try:
        written = await _write(session, plan, scan)
        counts.update(rewrite=written, skipped=len(listed) - written)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        await _audit(approval, "failed", error=type(exc).__name__, **counts)
        raise
    return written


async def _rewrite_slm(approval: "Approval", slm_ids: list[uuid.UUID]) -> tuple[bool, str]:
    """Ask the SLM to rewrite its listed ids, only now that a human approved. A failure leaves the SLM rows
    untouched and is recorded in the durable audit entry and logged, never swallowed. Returns (ok, comment)."""
    if not slm_ids:
        return True, ""
    try:
        result = await request_slm_rewrite(slm_ids, approval.id)
    except Exception as exc:
        logger.error("approval %s: the SLM rewrite failed: %s", approval.id, type(exc).__name__)
        await _audit(approval, "slm_failed", slm_listed=len(slm_ids), error=type(exc).__name__)
        return False, (
            f" The SLM rewrite did not complete ({type(exc).__name__}); its outcome could not be confirmed,"
            " so the SLM users may or may not have changed. Re-run the audit to see their state."
        )
    await _audit(approval, "slm_success", slm_listed=len(slm_ids), slm_rewritten=result.get("rewritten"))
    return True, f" The SLM rewrote {result.get('rewritten')} and skipped {result.get('skipped')}."


async def execute_legacy_email_rewrite(approval: "Approval", session: "AsyncSession") -> None:
    """Rewrite the approved, still-qualifying users' email: intent entry, the writes, then the outcome."""
    require_approved(approval, ACTION, "the rewrite")
    if verified_decider(approval) is None:
        raise ActionRefused(f"approval {approval.id} has no verified decider; the rewrite is refused")
    listed, slm_ids = _listed_ids(approval), _listed_ids(approval, "slm_ids")
    if not listed and not slm_ids:
        raise ActionRefused(f"approval {approval.id} lists no user ids; the rewrite is refused")
    counts = {"listed": len(listed), "slm_listed": len(slm_ids)}
    await _record_attempt(approval, counts)
    rewritten = await _rewrite_backend(approval, session, listed, counts)
    await _audit(approval, "success", **counts)
    slm_ok, slm_note = await _rewrite_slm(approval, slm_ids)
    body = f"Rewrote {rewritten} user email(s); skipped {counts['skipped']} that no longer qualified.{slm_note}"
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()
    if not slm_ok:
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
