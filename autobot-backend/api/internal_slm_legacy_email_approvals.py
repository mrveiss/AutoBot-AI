# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Internal API: the SLM reads a legacy-email rewrite approval before it writes anything (#18395, #17038).

    GET /api/internal/slm/legacy-email-approvals/{id}     (X-Internal-API-Key only)

The shared internal key proves a service, not a human decision, so the SLM's rewrite asks here first. This
answers only what the SLM must check: the approval's status, the action it names and the SLM user ids it lists.
Never an email, a decider or anything else from the approval. Read only; the SLM refuses replays itself.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth.internal_api_key import require_internal_api_key
from models.approval import Approval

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
    context = approval.context or {}
    ids = context.get("slm_ids")
    return LegacyEmailApproval(
        status=str(approval.status),
        action=context.get("action"),
        slm_ids=[str(i) for i in ids] if isinstance(ids, list) else [],
    )
