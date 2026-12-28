# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin API: report ownerless chat sessions and PROPOSE an owner for one (#20030).

Endpoints:
    GET  /api/admin/ownerless-chat-sessions           read only -- ids and a count, no content
    POST /api/admin/ownerless-chat-sessions/requests  PROPOSE an owner -- creates a PENDING approval

Neither route writes an owner. Nothing runs until a human approves it in the Approvals inbox, and it is
never auto-approved (#17038). The executor lives in ``services.chat_session_owner_action``.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_ownerless_chat_sessions import (
    OwnerlessChatSessionRequest,
    OwnerlessChatSessionRequestResponse,
    OwnerlessChatSessionsReport,
)
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from models.approval import Approval, ApprovalStatus, ApprovalType
from services.approval_gate_service import ApprovalGateService
from services.chat_session_owner_action import (
    ACTION,
    active_user_id,
    ownerless_report,
    register_owner_assign_action,
    session_is_ownerless,
)
from utils.chat_utils import get_chat_history_manager

router = APIRouter(prefix="/admin", dependencies=[Depends(check_admin_permission)])

# Registered at this router's import time so the executor exists before any approve().
register_owner_assign_action()

#: ``Approval.title`` is ``String(255)``.
APPROVAL_TITLE_MAX = 255


async def _pending_proposal_id(session: AsyncSession, session_id: str) -> str | None:
    query = select(Approval.id).where(
        Approval.status == ApprovalStatus.PENDING.value,
        Approval.context["action"].astext == ACTION,
        Approval.context["session_id"].astext == session_id,
    )
    found = (await session.execute(query)).scalars().first()
    return str(found) if found else None


@router.get("/ownerless-chat-sessions", response_model=OwnerlessChatSessionsReport)
async def ownerless_chat_sessions(request: Request) -> OwnerlessChatSessionsReport:
    """Read only: which sessions record no owner."""
    ownerless, unreadable = await ownerless_report(get_chat_history_manager(request))
    return OwnerlessChatSessionsReport(count=len(ownerless), session_ids=ownerless, unreadable=unreadable)


@router.post(
    "/ownerless-chat-sessions/requests",
    response_model=OwnerlessChatSessionRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def propose_chat_session_owner(
    body: OwnerlessChatSessionRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> OwnerlessChatSessionRequestResponse:
    """Propose an owner -- a request, not an execution. Refused unless the session is ownerless and the user exists."""
    requester = current_user.get("id") or current_user.get("user_id")  # as the approve route reads the decider
    if not requester:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "The proposal cannot be attributed to a verified user")
    if not await session_is_ownerless(get_chat_history_manager(request), body.session_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "That session is not in the ownerless report")
    owner_id = await active_user_id(session, body.owner)
    if owner_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "That owner is not an active user")
    title = f"Give chat session {body.session_id} to {body.owner}"
    if len(title) > APPROVAL_TITLE_MAX:  # the column is String(255): the insert would fail with a 500
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The session id and owner are too long for a title")
    if await _pending_proposal_id(session, body.session_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "That session already has a pending proposal")
    try:
        approval = await ApprovalGateService(session).create_approval(
            title=title,
            approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
            description="This session has no owner. Approving lets the named user read everything in it (#20025).",
            requested_by_agent=f"chat-session-owner:{requester}",
            # owner_id binds the proposal to the account validated now: a rename cannot hand it to another.
            context={"action": ACTION, "session_id": body.session_id, "owner": body.owner, "owner_id": owner_id},
        )
    except IntegrityError:  # uq_approvals_pending_chat_session_owner: a concurrent request won
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "That session already has a pending proposal") from None
    return OwnerlessChatSessionRequestResponse(approval_id=str(approval.id), status=approval.status, action=ACTION)
