# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Internal API: the SLM reads a legacy-email rewrite approval before it writes anything (#18395, #17038).

    GET  /api/internal/slm/legacy-email-approvals/{id}          (X-Internal-API-Key only)
    POST /api/internal/slm/legacy-email-approvals/{id}/claim    (spends the approval once; later claims 409)

The shared internal key proves a service, not a human decision, so the SLM's rewrite asks here first. This
answers only what the SLM must check: the approval's status, the action it names and the SLM user ids it lists.
Never an email, a decider or anything else from the approval. The claim marks it consumed with one atomic
UPDATE, so concurrent rewrites cannot both pass. A failed rewrite after a claim is retried by the next audit's
NEW proposal, never by un-claiming (the re-audit is the retry).
"""

from __future__ import annotations

import uuid

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import Update, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import literal

from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth.internal_api_key import require_internal_api_key
from autobot_shared.user_management.legacy_email_scan import REWRITE_ACTION
from models.approval import Approval, ApprovalStatus
from services.approval_execution import CONSUMED_KEY

#: The caller named on the service-key admission audit row (#16333).
SLM_CALLER = "slm-legacy-email-rewrite"

router = APIRouter(prefix="/internal/slm", dependencies=[Depends(require_internal_api_key), Depends(get_current_user)])


class LegacyEmailApproval(BaseModel):
    """What the SLM needs to verify a rewrite request, and nothing more."""

    status: str
    action: str | None = None
    slm_ids: list[str] = []


@router.get("/legacy-email-approvals/{approval_id}", response_model=LegacyEmailApproval)
@service_opt_in(SLM_CALLER)
async def read_legacy_email_approval(
    approval_id: uuid.UUID, session: AsyncSession = Depends(get_db_session)
) -> LegacyEmailApproval:
    """The approval's status, action and listed SLM ids; 404 for an unknown approval."""
    approval = await session.get(Approval, approval_id)
    if approval is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such approval")
    return _answer(approval)


def _answer(approval: Approval) -> LegacyEmailApproval:
    """The three fields the SLM may see, from *approval*."""
    context = approval.context or {}
    ids = context.get("slm_ids")
    return LegacyEmailApproval(
        status=str(approval.status),
        action=context.get("action"),
        slm_ids=[str(i) for i in ids] if isinstance(ids, list) else [],
    )


def legacy_email_claim_statement(approval_id: uuid.UUID) -> Update:
    """The one atomic UPDATE that spends *approval_id*: approved, this action, not yet consumed."""
    spent = {CONSUMED_KEY: datetime.now(timezone.utc).isoformat()}
    return (
        update(Approval)
        .where(
            Approval.id == approval_id,
            Approval.status == ApprovalStatus.APPROVED.value,
            Approval.context["action"].astext == REWRITE_ACTION,
            Approval.context[CONSUMED_KEY].astext.is_(None),
        )
        .values(context=Approval.context.concat(literal(spent, JSONB)))
    )


def _refusal(approval: Approval) -> str:
    """Why the guarded UPDATE matched nothing for the existing *approval* (checked in the UPDATE's order)."""
    context = approval.context or {}
    if str(approval.status) != ApprovalStatus.APPROVED.value:
        return "approval is not approved"
    if context.get("action") != REWRITE_ACTION:
        return "approval names another action"
    return "approval already used"


@router.post("/legacy-email-approvals/{approval_id}/claim", response_model=LegacyEmailApproval)
@service_opt_in(SLM_CALLER)
async def claim_legacy_email_approval(
    approval_id: uuid.UUID, session: AsyncSession = Depends(get_db_session)
) -> LegacyEmailApproval:
    """Spend an approved rewrite approval once: the first claim gets its fields, any other 409, unknown 404."""
    result = await session.execute(legacy_email_claim_statement(approval_id))
    if result.rowcount != 1:
        await session.rollback()
        existing = await session.get(Approval, approval_id)
        if existing is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such approval")
        raise HTTPException(status.HTTP_409_CONFLICT, _refusal(existing))
    await session.commit()
    return _answer(await session.get(Approval, approval_id))
