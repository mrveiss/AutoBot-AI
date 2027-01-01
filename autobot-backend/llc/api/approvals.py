# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC board approval gates API routes (GH#8214).

Routes:
  POST   /api/llc/approvals               — request approval
  GET    /api/llc/approvals               — list pending, or with decided=true the decided (company_id required)
  POST   /api/llc/approvals/{id}/decide   — approve or reject
  GET    /api/llc/companies/{id}/approvals/pending-count — pending count
"""

import uuid
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.approval_decision_refusals import content_changed, require_named_version
from api.approval_gates_nested import build_comments
from api.schemas_approvals import APPROVAL_COMMENT_MAX_CHARS, ApprovalCommentResponse
from api.user_management.dependencies import get_current_user, require_org_context
from api.user_management.human_decider import classify_author_type, require_interactive_human
from autobot_shared.http_refusal import fixed_refusal, http_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.redaction import safe_log_text
from autobot_shared.ssot_constants import QueryDefaults
from llc.deps import SESSION_DEP, assert_company_access, load_authorized, service_dep
from models.approval import Approval
from services.ai_line_change_action import ACTION as LINE_CHANGE_ACTION
from services.approval_execution import is_server_only_action, run_post_approval_actions, set_verified_decider
from services.approval_version import ApprovalContentChanged, content_version
from services.project_backfill_action import ACTION as PROJECT_BACKFILL_ACTION
from user_management.services import TenantContext

from ..models.enums import ApprovalStatus, ApprovalType
from ..services.approval import (
    ApprovalHookError,
    ApprovalNotFoundError,
    ApprovalRequiredError,
    ApprovalService,
    ApprovalStateError,
)
from ..services.authz import NotAuthorisedError, require_company_admin_unless_platform
from ..services.code_source_removal import ACTION as REMOVAL_RETRY_ACTION
from ..services.code_source_removal_action import register_removal_retry_action

logger = get_logger(__name__)
# No router prefix: pending-count lives under /companies/{id}, and llc/api/__init__.py mounts this router once.
router = APIRouter(tags=["llc-approvals"])
_service = service_dep(ApprovalService)
register_removal_retry_action()  # #22642: company-scoped approvals are decided here, so the handler loads here


# ------------------------------------------------------------------
# Request / Response schemas
# ------------------------------------------------------------------


class ApprovalRequest(BaseModel):
    company_id: uuid.UUID
    type: ApprovalType
    payload: Dict[str, Any] = {}


# Decider recorded before 2026-09-18 (#17042) when the client named nobody
# (GH#8552). Only historic rows carry it: decisions are now attributed to the
# verified caller, so read it as "decided before attribution was enforced".
_BOARD_SENTINEL = uuid.UUID("00000000-0000-0000-0000-000000000001")


#: What a company approval can be decided as; the web app types its buttons by it (#23882).
CompanyDecision = Literal[ApprovalStatus.APPROVED, ApprovalStatus.REJECTED]


class ApprovalDecision(BaseModel):
    decision: CompanyDecision
    # Ignored since #17042: the decider is the verified caller, never the body.
    # Kept so older clients that still send it are logged rather than silently
    # accepted or rejected.
    decided_by_agent_id: Optional[uuid.UUID] = None
    # What the decider read (``ApprovalResponse.content_version``); required for destructive types and actions (#23882).
    content_version: Optional[str] = None
    # Why, in the decider's words; stored as their comment on the approval, only if this decision is recorded.
    note: Optional[str] = Field(None, max_length=APPROVAL_COMMENT_MAX_CHARS)


class ApprovalResponse(BaseModel):
    id: str
    company_id: str
    type: str
    status: str
    requested_by_agent_id: str
    payload: Dict[str, Any]
    decided_by_agent_id: Optional[str]
    decided_at: Optional[str]
    created_at: str
    updated_at: str
    content_version: Optional[str] = None  # send it back with a decision (#23882)
    comments: List[ApprovalCommentResponse] = Field(default_factory=list)  # status history and decision notes

    model_config = {"from_attributes": True}


# ------------------------------------------------------------------
# Endpoints
# ------------------------------------------------------------------


@router.post("/approvals", response_model=ApprovalResponse, status_code=201)
async def request_approval(
    body: ApprovalRequest,
    session: AsyncSession = SESSION_DEP,
    svc: ApprovalService = Depends(_service),
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ApprovalResponse:
    """Create a pending approval gate record."""
    assert_company_access(ctx, body.company_id)
    _refuse_unrequestable(body)
    if is_server_only_action(body.payload.get("action")):
        # #18430: this route lets the caller write both the payload and the requester; a four-eyes rule would be moot.
        raise HTTPException(status_code=403, detail="this action can be proposed only by the server")
    try:
        async with session.begin():
            approval = await svc.request_approval(
                session,
                company_id=body.company_id,
                gate_type=body.type,
                payload=body.payload,
                requested_by=_recorded_requester(ctx),  # the verified caller; the body names no requester (#20521)
                actor_user_id=ctx.user_id,
            )
    except ApprovalHookError as exc:
        raise http_refusal(422, exc, scope="approvals.request_approval") from None
    await svc.publish_requested(approval)
    return _to_response(approval)


@router.get("/approvals", response_model=List[ApprovalResponse])
async def list_pending(
    company_id: str = Query(..., description="Filter by company"),
    type: Optional[ApprovalType] = Query(None, description="Filter by gate type"),
    decided: bool = Query(False, description="The decided ones with their notes, newest first, not those waiting"),
    limit: int = Query(QueryDefaults.DEFAULT_PAGE_SIZE, ge=1, le=200, description="Most decided ones to return"),
    session: AsyncSession = SESSION_DEP,
    svc: ApprovalService = Depends(_service),
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[ApprovalResponse]:
    """List the pending approvals of a company, or the latest decided ones."""
    try:
        cid = uuid.UUID(company_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid company_id UUID")

    assert_company_access(ctx, cid)
    if decided:
        approvals = await svc.get_decided(session, cid, gate_type=type, limit=limit)
    else:
        approvals = await svc.get_pending(session, cid, gate_type=type)
    return [_to_response(a) for a in approvals]


class PendingCountResponse(BaseModel):
    company_id: str
    pending: int


@router.get("/companies/{company_id}/approvals/pending-count", response_model=PendingCountResponse)
async def pending_count(
    company_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    svc: ApprovalService = Depends(_service),
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> PendingCountResponse:
    """How many approvals await the board in this company (sidebar badge)."""
    assert_company_access(ctx, company_id)
    return PendingCountResponse(company_id=str(company_id), pending=await svc.count_pending(session, company_id))


@router.post("/approvals/{approval_id}/decide", response_model=ApprovalResponse)
async def decide_approval(
    approval_id: str,
    body: ApprovalDecision,
    session: AsyncSession = SESSION_DEP,
    svc: ApprovalService = Depends(_service),
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ApprovalResponse:
    """Approve or reject a pending approval, attributed to the verified caller (#17042)."""
    require_interactive_human(current_user, "LLC approval decision")
    decided_by = _verified_decider(ctx, body)
    authorized = await _company_approval(session, approval_id, ctx)
    author_type = classify_author_type(current_user)

    approval = await _record_decision(session, svc, authorized, body, ctx, decided_by, author_type)

    await svc.finish_decision(approval)  # GH#8214: what an approved hire / budget override needs after the commit
    await svc.publish_decided(approval, body.decision)
    await svc.log_decision_to_kb(approval)  # GH#8243: index to decisions KB
    if body.decision == ApprovalStatus.APPROVED:
        # #18430: this route decided an approval without ever running what it proposed. Same dispatcher as
        # the generic route, but ONLY for the AI-line change, project backfill (#18978) and code-source removal
        # retry (#22642), all server-only and behind the board check above: approvals here are self-created with
        # arbitrary payloads, and running any registered action from one is the #17161 class.
        set_verified_decider(approval, decided_by)  # the verified caller (ctx.user_id), see _verified_decider
        await run_post_approval_actions(
            approval, session, only=frozenset({LINE_CHANGE_ACTION, PROJECT_BACKFILL_ACTION, REMOVAL_RETRY_ACTION})
        )
    await session.refresh(approval, attribute_names=["comments"])
    return _to_response(approval)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


async def _company_approval(session: AsyncSession, approval_id: str, ctx: TenantContext) -> Approval:
    """The company approval *approval_id* names, tenant-checked; anything else is 422 or 404."""
    try:
        aid = uuid.UUID(approval_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid approval_id UUID")
    # IDOR: derive the owning company from the row and tenant-check it (GH#12148).
    approval = await load_authorized(session, Approval, aid, ctx, not_found_detail="Approval not found")
    # load_authorized's platform-admin exemption skips the company_id comparison outright, so an admin could
    # otherwise reach a NULL-company_id (general, non-LLC) row through this LLC-scoped route (#17043 review).
    # Refused like any other cross-scope row: 404, existence hidden.
    if approval.company_id is None:
        raise HTTPException(status_code=404, detail="Approval not found")
    return approval


async def _record_decision(
    session: AsyncSession,
    svc: ApprovalService,
    authorized: Approval,
    body: ApprovalDecision,
    ctx: TenantContext,
    decided_by: uuid.UUID,
    author_type: str,
) -> Approval:
    """Check the board role, record the decision and commit; every refusal rolls back and is answered."""
    # #18430: ``load_authorized`` already began this session's transaction, so ``async with session.begin()``
    # raised "a transaction is already begun" for every real decision. Commit the transaction that is open.
    try:
        # Board only: owner/admin of THIS company (or a platform admin), never the requesting agent --
        # an agent credential is already refused by require_interactive_human in the route.
        await require_company_admin_unless_platform(
            session, authorized.company_id, ctx.user_id, platform_admin=ctx.is_platform_admin
        )
        require_named_version(authorized, body.content_version)
        approval = await svc.decide(
            session,
            approval_id=authorized.id,
            decision=body.decision,
            decided_by=decided_by,
            content_version=body.content_version,
            note=body.note,
            author_type=author_type,
        )
        await session.commit()
    except Exception as exc:
        refusal = _decision_refusal(exc, authorized.id)  # before the rollback expires the row it may read
        await session.rollback()
        if refusal is None:
            raise
        raise refusal from None
    return approval


def _decision_refusal(exc: Exception, approval_id: uuid.UUID) -> HTTPException | None:
    """The answer for a decision the service or the board check refused; ``None`` for anything else."""
    if isinstance(exc, ApprovalContentChanged):
        return content_changed(_to_response(exc.approval))
    if isinstance(exc, NotAuthorisedError):
        logger.warning("Refused approval decision on %s: %s", approval_id, safe_log_text(repr(exc)))
        return HTTPException(status_code=403, detail="Only a company owner or admin may decide an approval")
    if isinstance(exc, ApprovalHookError):
        left = "Approval %s left pending: its action could not be applied: %s"
        logger.warning(left, approval_id, safe_log_text(repr(exc)))
        detail = "The approved action could not be applied; the approval is still pending"
        return HTTPException(status_code=409, detail=detail)
    if isinstance(exc, ApprovalNotFoundError):
        logger.error("Exception in API handler: %s", safe_log_text(repr(exc)))
        return fixed_refusal(404)
    if isinstance(exc, (ApprovalStateError, ApprovalRequiredError)):
        return fixed_refusal(409)
    return None


def _refuse_unrequestable(body: ApprovalRequest) -> None:
    """422 unless this route may create *body*, whose payload is executed when approved (GH#8214)."""
    if body.type == ApprovalType.HIRE:
        # A hire is requested only by the hire route, which fixes the agent id and validates the adapter.
        raise HTTPException(status_code=422, detail="A hire approval is requested through the agent-hires route")


def _recorded_requester(ctx: TenantContext) -> uuid.UUID:
    """Who the approval records as having asked: the verified caller, for every type (#20521, #8214).

    A requester the body could name would let the one who asked also approve with a second admin present, and
    would let any caller put another person's name on a request. A credential with no user id is refused the
    way ``_common.actor_id`` refuses it on every other route that records the caller (401): the agent keys are
    accepted only on the agent API, so this route has no agent identity it could record.
    """
    if ctx.user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return ctx.user_id


def _verified_decider(ctx: TenantContext, body: ApprovalDecision) -> uuid.UUID:
    """The verified caller's user id; a client-supplied decider is ignored (#17042)."""
    if body.decided_by_agent_id is not None:
        logger.warning(
            "Ignoring client-supplied decided_by_agent_id=%s; recording the verified caller %s",
            body.decided_by_agent_id,
            ctx.user_id,
        )
    # Every interactive login carries a UUID user id (api/auth.py sets it from the
    # users table), so this refuses only a caller the system cannot name. If the
    # login payload ever stops carrying it, people are refused here, not misattributed.
    if ctx.user_id is None:
        raise HTTPException(status_code=403, detail="The decision cannot be attributed to a verified user")
    return ctx.user_id


def _to_response(approval: Any) -> ApprovalResponse:
    """Build the unchanged wire response from an ``Approval`` row (#17043).

    Field *names* on the wire (``type``, ``payload``, ``requested_by_agent_id``,
    ``decided_by_agent_id``) are the pre-merge contract; the attributes read
    off ``approval`` are the unified model's (``approval_type``, ``context``,
    ``requested_by_agent``, ``decided_by_user``). ``comments`` are those the caller loaded: a route that
    answers with a stored approval loads them first; a new request has none, and a 409 carries none.
    """
    return ApprovalResponse(
        id=str(approval.id),
        company_id=str(approval.company_id),
        type=approval.approval_type,
        status=approval.status,
        requested_by_agent_id=approval.requested_by_agent,
        payload=approval.context or {},
        decided_by_agent_id=approval.decided_by_user,
        decided_at=approval.decided_at.isoformat() if approval.decided_at else None,
        created_at=approval.created_at.isoformat(),
        updated_at=approval.updated_at.isoformat(),
        content_version=content_version(approval),
        comments=build_comments(approval) if "comments" in vars(approval) else [],  # never a lazy load
    )


__all__ = ["router"]
