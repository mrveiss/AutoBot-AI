# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's side of the legacy-email rewrite: a read-only listing and a narrow, approved rewrite (#18395, #17038).

The SLM keeps its own ``users`` table and has no approval queue. The main app's audit reads the listing, files
ONE proposal in its own queue, and calls the rewrite only after a human approved it there. Only a holder of
the internal service key may call either route, never a user token.

The listing returns ids, a flag and an opaque group ordinal, never an email. The rewrite re-reads the table,
rewrites only the listed ids that still differ and collide with nothing, sets ``email`` and nothing else, and
commits an audit entry before the first write. It writes nothing until the backend confirms the approval: a
human approved it, it names this action, it lists every requested id, and it has not been used here (#17038).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.security import create_audit_log
from autobot_shared.auth.internal_api_key import verify_internal_api_key
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.legacy_email_scan import (
    REWRITE_ACTION,
    REWRITE_MAX_IDS,
    EmailScan,
    guarded_rewrite,
    scan_users,
)
from services.legacy_email_approval import RewriteRefused, verify_approval
from user_management.database import get_slm_db
from user_management.models.user import User

logger = get_logger(__name__)

router = APIRouter(prefix="/internal", tags=["internal"])

BATCH_SIZE = env_int_clamped("AUTOBOT_USER_EMAIL_AUDIT_BATCH_SIZE", 500, min_v=50)
_AUDIT_ACTION = REWRITE_ACTION


class LegacyEmailRow(BaseModel):
    """One user the audit must look at. No email, ever."""

    id: uuid.UUID
    needs_normalising: bool
    collision_group: int | None = None


class RewriteRequest(BaseModel):
    """The ids a human approved, and the approval that says so."""

    approval_id: uuid.UUID
    user_ids: list[uuid.UUID] = Field(min_length=1, max_length=REWRITE_MAX_IDS)


class RewriteResponse(BaseModel):
    """Counts only."""

    listed: int
    rewritten: int
    skipped: int


def _require_key(provided: str | None) -> None:
    if not verify_internal_api_key(provided):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "internal service key required")


def _rows(scan: EmailScan) -> list[LegacyEmailRow]:
    """Only rows that differ or collide, in a stable order."""
    ids = sorted(set(scan.fixable) | scan.collisions)
    return [LegacyEmailRow(id=i, needs_normalising=i in scan.fixable, collision_group=scan.groups.get(i)) for i in ids]


def _plan(listed: list[uuid.UUID], scan: EmailScan) -> dict[uuid.UUID, str]:
    """Listed ids that still differ and collide with nothing, mapped to the email they will be given."""
    return {i: scan.fixable[i] for i in dict.fromkeys(listed) if i in scan.fixable and i not in scan.collisions}


async def _audit(session: AsyncSession, body: RewriteRequest, result: str, **counts: object) -> None:
    """Committed at once, so the entry stands whatever the writes do. Counts and ids only."""
    await create_audit_log(
        session,
        category="security",
        action=_AUDIT_ACTION,
        resource_type="users",
        resource_id=str(body.approval_id),
        description=f"Legacy user emails rewritten to their normalised form: {result}",
        success=result not in ("failed", "refused"),
        extra_data={"approval_id": str(body.approval_id), "result": result, **counts},
    )
    await session.commit()


async def _verified_or_refuse(session: AsyncSession, body: RewriteRequest) -> None:
    """Refuse, audited and with nothing written, unless the backend's approval authorizes these ids."""
    try:
        await verify_approval(session, str(body.approval_id), body.user_ids)
    except RewriteRefused as refusal:
        await _audit(session, body, "refused", reason=refusal.reason, listed=len(body.user_ids))
        raise HTTPException(refusal.status_code, refusal.reason) from refusal


@router.get("/legacy-emails", response_model=list[LegacyEmailRow])
async def list_legacy_emails(
    session: Annotated[AsyncSession, Depends(get_slm_db)],
    x_internal_api_key: Annotated[str | None, Header()] = None,
) -> list[LegacyEmailRow]:
    """Users whose stored email differs from its normalised form, or collides once normalised. Read only."""
    _require_key(x_internal_api_key)
    return _rows(await scan_users(session, User, BATCH_SIZE))


@router.post("/legacy-emails/rewrite", response_model=RewriteResponse)
async def rewrite_legacy_emails(
    body: RewriteRequest,
    session: Annotated[AsyncSession, Depends(get_slm_db)],
    x_internal_api_key: Annotated[str | None, Header()] = None,
) -> RewriteResponse:
    """Rewrite the listed users' email, re-validated against the table now; a skipped id is never forced."""
    _require_key(x_internal_api_key)
    await _verified_or_refuse(session, body)
    scan = await scan_users(session, User, BATCH_SIZE)
    plan = _plan(body.user_ids, scan)
    counts = {"listed": len(body.user_ids), "rewritten": len(plan), "skipped": len(body.user_ids) - len(plan)}
    await _audit(session, body, "attempted", **counts)
    try:
        written = 0
        for user_id in plan:  # only while the row still holds the email the scan read: a newer one is never undone
            written += int((await session.execute(guarded_rewrite(User, user_id, scan))).rowcount or 0)
        counts.update(rewritten=written, skipped=len(body.user_ids) - written)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        await _audit(session, body, "failed", error=type(exc).__name__, **counts)
        logger.error("legacy email rewrite failed: %s", type(exc).__name__)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "the rewrite failed") from exc
    await _audit(session, body, "success", **counts)
    return RewriteResponse(**counts)
