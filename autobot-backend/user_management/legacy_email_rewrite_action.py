# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rewrite legacy user emails only after a human approved the proposal (#18395, #17038).

The proposal (``user_management.legacy_email_audit``) lists user ids. This handler runs when an admin
approves it. It trusts nothing in the proposal but the ids: it scans the users again, keeps only the listed
ids whose stored email STILL differs from its normalised form and collides with no other row, and sets
``email`` on those rows and nothing else. A listed id that no longer qualifies is skipped, never forced.

The paper trail comes first: a durable "intent" audit entry is committed before the first write, and no
committed entry means no write. Entries carry counts, never emails.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import update

from autobot_shared.logging_manager import get_logger
from models.approval import Approval, ApprovalComment
from services.approval_execution import ActionRefused, register_post_approval_action, verified_decider
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log
from services.kb_approved_delete import require_approved
from user_management.legacy_email_audit import ACTION, PROPOSED_BY, EmailScan, scan_legacy_emails
from user_management.models.user import User

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)


def _listed_ids(approval: "Approval") -> list[uuid.UUID]:
    """The user ids the proposal names; a malformed list refuses the whole action."""
    raw = (approval.context or {}).get("user_ids")
    try:
        if not isinstance(raw, list) or not raw:
            raise ValueError("no ids")
        return [uuid.UUID(str(item)) for item in raw]
    except ValueError as exc:
        raise ActionRefused(f"approval {approval.id} lists no valid user ids; the rewrite is refused") from exc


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


async def _write(session: "AsyncSession", plan: dict[uuid.UUID, str]) -> None:
    for user_id, email in plan.items():
        await session.execute(update(User).where(User.id == user_id).values(email=email))


async def execute_legacy_email_rewrite(approval: "Approval", session: "AsyncSession") -> None:
    """Rewrite the approved, still-qualifying users' email: intent entry, the writes, then the outcome."""
    require_approved(approval, ACTION, "the rewrite")
    if verified_decider(approval) is None:
        raise ActionRefused(f"approval {approval.id} has no verified decider; the rewrite is refused")
    listed = _listed_ids(approval)
    plan = _plan(listed, await scan_legacy_emails(session))
    counts = {"listed": len(listed), "rewrite": len(plan), "skipped": len(listed) - len(plan)}
    if not await _audit(approval, "attempted", **counts):
        raise ActionRefused(f"approval {approval.id}: the audit entry could not be written; the rewrite is refused")
    try:
        await _write(session, plan)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        await _audit(approval, "failed", error=type(exc).__name__, **counts)
        raise
    await _audit(approval, "success", **counts)
    body = f"Rewrote {counts['rewrite']} user email(s); skipped {counts['skipped']} that no longer qualified."
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


def register_legacy_email_rewrite_action() -> None:
    """Idempotent: re-registering replaces the same key with an equal handler."""
    register_post_approval_action(
        ACTION, execute_legacy_email_rewrite, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = ["execute_legacy_email_rewrite", "register_legacy_email_rewrite_action"]
