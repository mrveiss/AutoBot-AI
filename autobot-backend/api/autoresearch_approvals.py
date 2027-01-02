# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ``/autoresearch/approvals`` addresses, answered from the ``approvals`` table (#13421).

Mounted at ``/autoresearch`` beside ``services/autoresearch/routes.py``; they live here because a
decision needs the api layer, which a service may not import (#22290). A decision goes through
``ApprovalGateService`` like one taken in the inbox, and so, like that one, needs a person signed
in interactively.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_autoresearch_approvals import (
    ApprovalDecisionRecorded,
    ApprovalDecisionRequest,
    ApprovalRequestList,
)
from api.user_management.dependencies import get_db_session
from api.user_management.human_decider import classify_author_type, require_interactive_human
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.http_refusal import fixed_refusal
from services.approval_gate_service import ApprovalGateService
from services.autoresearch.approval_records import find_pending, pending_requests

router = APIRouter(tags=["autoresearch"])


@router.get("/approvals/pending", response_model=ApprovalRequestList)
async def list_pending_approvals(
    _admin: bool = Depends(check_admin_permission),
    db: AsyncSession = Depends(get_db_session),
):
    """List pending approval requests."""
    return {"approvals": await pending_requests(db)}


@router.post("/approvals/{session_id}/{experiment_id}", response_model=ApprovalDecisionRecorded)
async def submit_approval_decision(
    session_id: str,
    experiment_id: str,
    body: ApprovalDecisionRequest,
    _admin: bool = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
):
    """Submit approve/reject decision for an experiment."""
    require_interactive_human(current_user, "autoresearch approval decision")
    approval_id = await find_pending(db, session_id, experiment_id)
    if approval_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval request not found")
    service = ApprovalGateService(db)
    decide = service.approve if body.decision == "approved" else service.reject
    try:
        await decide(
            approval_id,
            current_user.get("username", "unknown"),
            author_type=classify_author_type(current_user),
        )
    except ValueError:
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST)
    return {"session_id": session_id, "experiment_id": experiment_id, "decision": body.decision}
