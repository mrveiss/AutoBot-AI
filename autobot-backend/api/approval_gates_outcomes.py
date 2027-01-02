# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a waiting request can still run, and which approved ones did not complete (#24664).

Mounted by ``api/approval_gates.py``. Both routes read only and answer with fixed codes, ids, titles and times.
"""

import uuid
from datetime import timedelta
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.approval_gates_approver import may_approve_action
from api.schemas_approvals import FailedOutcomeResponse, RunnabilityResponse
from api.user_management.dependencies import get_db_session
from api.user_management.human_decider import is_interactive_human
from auth_middleware import get_current_user
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.env_registry import env
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalComment, ApprovalStatus
from services.approval_action_facts import blocked_reason
from services.approval_execution import (
    NOT_COMPLETED_COMMENT,
    NOT_DONE_REASON,
    action_has_review,
    unapprovable_code,
)
from services.approval_gate_service import ApprovalGateService

router = APIRouter()

#: The most outcomes one read lists, newest first, and how long one stays listed.
_LISTED = 50
_LISTED_DAYS = int(env("AUTOBOT_APPROVAL_OUTCOME_LIST_DAYS"))


def _outcome_of(comments: list[str]) -> str:
    """A stable code from the dispatcher's own failure comment; the comment's text never leaves the server."""
    return "incomplete" if any(body.endswith(NOT_DONE_REASON) for body in comments) else "failed"


@router.get("/approval-gates/failed-outcomes", response_model=List[FailedOutcomeResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="list_failed_outcomes", error_code_prefix="APPROVAL_GATES"
)
async def list_failed_outcomes(
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """The caller's own approvals of the listed days whose action did not complete, newest first."""
    deciders = [str(v) for v in (current_user.get(k) for k in ("username", "id", "user_id")) if v]
    is_failure = (ApprovalComment.author_type == "system", ApprovalComment.body.like(NOT_COMPLETED_COMMENT))
    query = (
        select(Approval)
        .where(
            Approval.status == ApprovalStatus.APPROVED.value,
            Approval.decided_by_user.in_(deciders),
            Approval.decided_at >= now_utc() - timedelta(days=_LISTED_DAYS),
            exists(select(ApprovalComment.id).where(ApprovalComment.approval_id == Approval.id, *is_failure)),
        )
        .order_by(Approval.decided_at.desc())
        .limit(_LISTED)
    )
    rows = (await session.execute(query)).scalars().all()
    said = select(ApprovalComment).where(ApprovalComment.approval_id.in_([a.id for a in rows]), *is_failure)
    comments = (await session.execute(said)).scalars().all()
    return [
        FailedOutcomeResponse(
            approval_id=str(a.id),
            title=a.title,
            decided_at=a.decided_at.isoformat() if a.decided_at else None,
            outcome=_outcome_of([c.body for c in comments if c.approval_id == a.id]),
        )
        for a in rows
    ]


def _gets_verdict(approval: Approval, user: dict) -> bool:
    """A person who may approve it; where the action has its own review, the role alone says so only for an admin."""
    if not is_interactive_human(user) or not may_approve_action(approval, user):
        return False
    return is_admin_role(user.get("role")) or not action_has_review((approval.context or {}).get("action"))


@router.get("/approval-gates/{approval_id}/runnability", response_model=RunnabilityResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="approval_runnability", error_code_prefix="APPROVAL_GATES"
)
async def approval_runnability(
    approval_id: uuid.UUID,
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Whether a pending request can still be carried out; a verdict only for someone who may approve it."""
    approval = await ApprovalGateService(session).get_visible(
        approval_id, viewer=current_user.get("username"), is_admin=is_admin_role(current_user.get("role"))
    )
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Approval {approval_id} not found")
    if approval.status != ApprovalStatus.PENDING.value or not _gets_verdict(approval, current_user):
        return RunnabilityResponse()
    code = await unapprovable_code((approval.context or {}).get("action"))
    return RunnabilityResponse(blocked_reason=code or await blocked_reason(approval, session))
