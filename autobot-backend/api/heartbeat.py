# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Heartbeat API (#1407)

Endpoints for heartbeat configuration, run history, wakeup requests,
and agent runtime state inspection.
"""

import uuid
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api.heartbeat_controls import (
    Control,
    apply_control,
    apply_resume,
    halt_changes,
    reinstate_pause_changes,
    resume_changes,
    start_if_active,
)
from api.heartbeat_responses import (
    _run_to_response,
    _state_to_response,
    _wakeup_to_response,
)
from api.heartbeat_resume_request import (
    queue_resume_request,
    register_resume_request_action,
    withdraw_resume_request,
)
from api.heartbeat_scope import AgentScope, manage_scope, may_see_user, read_scope
from api.schemas_heartbeat import (
    AgentErrorRequest,
    AgentPauseRequest,
    AgentRecoverRequest,
    AgentResumeRequest,
    AgentTerminateRequest,
    HeartbeatConfigRequest,
    HeartbeatConfigResponse,
)
from api.schemas_system import (
    HeartbeatRunResponse,
    HeartbeatTriggerResponse,
    HeartbeatWakeupQueuedResponse,
    WakeupRequestCreate,
    WakeupRequestResponse,
)
from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import require_audit_actor_id
from autobot_shared.time_utils import now_utc
from llc.services.member_standing import display_name_of
from models.heartbeat import (
    DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    DEFAULT_MAX_RUN_DURATION_SECONDS,
    AgentRuntimeState,
    AgentWakeupRequest,
    HeartbeatRun,
    HeartbeatStatus,
    automatic_pause_id,
    holds_automatic_pause,
    new_control_id,
    status_before_stop,
)
from services.audit.taxonomy import AuditAction
from services.heartbeat_scheduler import HeartbeatScheduler, _find_state, _get_or_create_state

logger = get_logger(__name__)
router = APIRouter()

_scheduler: HeartbeatScheduler | None = None


def configure_scheduler(scheduler: HeartbeatScheduler) -> None:
    """Inject the shared HeartbeatScheduler instance (#1407)."""
    global _scheduler
    _scheduler = scheduler


def _get_scheduler() -> HeartbeatScheduler:
    """FastAPI dependency: return the active scheduler or 503."""
    if _scheduler is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Heartbeat scheduler not initialised",
        )
    return _scheduler


register_resume_request_action(_get_scheduler)  # with the router, so the handler exists before any approval


def _default_state(agent_id: str) -> AgentRuntimeState:
    """The state an agent with no row reports: heartbeat off, default timings. Never added to a session (#21992)."""
    return AgentRuntimeState(
        agent_id=agent_id,
        status=HeartbeatStatus.DISABLED.value,
        heartbeat_interval_seconds=DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        max_run_duration_seconds=DEFAULT_MAX_RUN_DURATION_SECONDS,
    )


@router.get("/{agent_id}/config", response_model=HeartbeatConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_heartbeat_config",
    error_code_prefix="HEARTBEAT",
)
async def get_heartbeat_config(
    agent_id: str,
    session: AsyncSession = Depends(get_db_session),
    scope: AgentScope = Depends(read_scope),
) -> HeartbeatConfigResponse:
    """Return heartbeat config and runtime state for an agent (#1407)."""
    state = await _find_state(session, agent_id) or _default_state(agent_id)  # a read writes nothing (#21992)
    return await _state_response(session, state, scope)


@router.put("/{agent_id}/config", response_model=HeartbeatConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_config",
    error_code_prefix="HEARTBEAT",
)
async def update_config(
    agent_id: str,
    body: HeartbeatConfigRequest,
    session: AsyncSession = Depends(get_db_session),
    scheduler: HeartbeatScheduler = Depends(_get_scheduler),
    scope: AgentScope = Depends(manage_scope),
) -> HeartbeatConfigResponse:
    """Update heartbeat config for an agent and sync the scheduler (#1407, GH#6476).

    409 for an agent that is paused, or in error under an automatic pause (#8734), or terminated.
    """
    state = await _get_or_create_state(session, agent_id, for_update=True)
    if state.status == HeartbeatStatus.TERMINATED.value:
        raise HTTPException(status_code=409, detail="Agent is terminated and cannot be reconfigured")
    # P0-2: block re-enable via config while PAUSED — use POST /{agent_id}/resume (GH#6476)
    if state.status == HeartbeatStatus.PAUSED.value:
        raise HTTPException(status_code=409, detail="Agent is paused; use POST /{agent_id}/resume to re-enable")
    if holds_automatic_pause(state):
        raise HTTPException(
            status_code=409, detail="Agent was paused automatically; use POST /{agent_id}/recover first"
        )
    was_enabled = state.heartbeat_enabled
    state.heartbeat_enabled = body.heartbeat_enabled  # drives status via hybrid setter
    state.heartbeat_interval_seconds = body.heartbeat_interval_seconds
    state.max_run_duration_seconds = body.max_run_duration_seconds
    await session.commit()
    await session.refresh(state)
    if body.heartbeat_enabled and not was_enabled:
        await scheduler.enable_agent(agent_id, body.heartbeat_interval_seconds)
    elif not body.heartbeat_enabled and was_enabled:
        await scheduler.disable_agent(agent_id)
    elif body.heartbeat_enabled and was_enabled:
        await scheduler.enable_agent(agent_id, body.heartbeat_interval_seconds)
    return await _state_response(session, state, scope)


@router.patch("/{agent_id}/session", response_model=HeartbeatConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_session",
    error_code_prefix="HEARTBEAT",
)
async def update_session(
    agent_id: str,
    body: Dict[str, Any],
    session: AsyncSession = Depends(get_db_session),
    scope: AgentScope = Depends(manage_scope),
) -> HeartbeatConfigResponse:
    """Persist agent session params (adapter-specific codec) (#1407)."""
    state = await _get_or_create_state(session, agent_id)
    if "session_params" in body:
        state.session_params = body["session_params"]
    if "current_task_id" in body:
        state.current_task_id = body["current_task_id"]
    if "extra" in body:
        state.extra = body["extra"]
    await session.commit()
    await session.refresh(state)
    return await _state_response(session, state, scope)


@router.get("/{agent_id}/runs", response_model=List[HeartbeatRunResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_runs",
    error_code_prefix="HEARTBEAT",
)
async def list_runs(
    agent_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
    _scope: AgentScope = Depends(read_scope),
) -> List[HeartbeatRunResponse]:
    """List recent heartbeat runs for an agent, newest first (#1407)."""
    result = await session.execute(
        select(HeartbeatRun)
        .where(HeartbeatRun.agent_id == agent_id)
        .options(selectinload(HeartbeatRun.events))
        .order_by(HeartbeatRun.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return [_run_to_response(r) for r in result.scalars().all()]


@router.get("/{agent_id}/runs/{run_id}", response_model=HeartbeatRunResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_run",
    error_code_prefix="HEARTBEAT",
)
async def get_run(
    agent_id: str,
    run_id: str,
    session: AsyncSession = Depends(get_db_session),
    _scope: AgentScope = Depends(read_scope),
) -> HeartbeatRunResponse:
    """Get a single heartbeat run with its events (#1407)."""
    try:
        run_uuid = uuid.UUID(run_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid run_id UUID")
    result = await session.execute(
        select(HeartbeatRun)
        .where(HeartbeatRun.id == run_uuid, HeartbeatRun.agent_id == agent_id)
        .options(selectinload(HeartbeatRun.events))
    )
    run = result.scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _run_to_response(run)


@router.post("/{agent_id}/wakeup", status_code=status.HTTP_202_ACCEPTED, response_model=HeartbeatWakeupQueuedResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="request_wakeup",
    error_code_prefix="HEARTBEAT",
)
async def request_wakeup(
    agent_id: str,
    body: WakeupRequestCreate,
    scheduler: HeartbeatScheduler = Depends(_get_scheduler),
    _scope: AgentScope = Depends(manage_scope),
) -> Dict[str, str]:
    """Queue an event-driven wakeup request for an agent; 409 with the reason when it would never be run
    (#1407, #24484)."""
    if (refusal := await scheduler.wakeup_refusal(agent_id)) is not None:
        raise HTTPException(status_code=409, detail=refusal)
    req_id = await scheduler.wakeup(
        agent_id=agent_id,
        context=body.context,
        priority=body.priority,
        reason=body.reason,
    )
    return {"id": req_id, "agent_id": agent_id, "status": "queued"}


@router.get("/{agent_id}/wakeup", response_model=List[WakeupRequestResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_wakeup_requests",
    error_code_prefix="HEARTBEAT",
)
async def list_wakeup_requests(
    agent_id: str,
    include_consumed: bool = Query(default=False),
    session: AsyncSession = Depends(get_db_session),
    _scope: AgentScope = Depends(read_scope),
) -> List[WakeupRequestResponse]:
    """List pending (or all) wakeup requests for an agent (#1407)."""
    q = select(AgentWakeupRequest).where(AgentWakeupRequest.agent_id == agent_id)
    if not include_consumed:
        q = q.where(AgentWakeupRequest.consumed_at.is_(None))
    result = await session.execute(q.order_by(AgentWakeupRequest.priority.desc()))
    return [_wakeup_to_response(r) for r in result.scalars().all()]


@router.post("/{agent_id}/trigger", status_code=status.HTTP_202_ACCEPTED, response_model=HeartbeatTriggerResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="trigger_manual",
    error_code_prefix="HEARTBEAT",
)
async def trigger_manual(
    agent_id: str,
    scheduler: HeartbeatScheduler = Depends(_get_scheduler),
    _scope: AgentScope = Depends(manage_scope),
) -> Dict[str, str]:
    """Immediately queue a manual heartbeat run for an agent; 409 with the reason when it may not run
    (#1407, #21992, #24484)."""
    if (refusal := await scheduler.trigger_now(agent_id)) is not None:
        raise HTTPException(status_code=409, detail=refusal)
    return {"agent_id": agent_id, "status": "triggered"}


def _claims_of(user: Any) -> Dict[str, Any]:
    """The verified caller's claims: ``user`` is the claims dict, or an object with them as attributes."""
    return user if isinstance(user, dict) else vars(user)


def _actor_id(user: Any) -> str:
    """The verified caller's audit actor id (human id or admitted service), 401 if none (#21136, #21368)."""
    return require_audit_actor_id(_claims_of(user))


def _must_ask_before_resume(state: AgentRuntimeState, user: Any) -> bool:
    """Whether this caller has to ask before the agent leaves its pause: an automatic one, and no admin (#8734)."""
    return holds_automatic_pause(state) and not is_admin_role(_claims_of(user).get("role") or "")


@router.post("/{agent_id}/pause", response_model=HeartbeatConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="pause_agent",
    error_code_prefix="HEARTBEAT",
)
async def pause_agent(
    agent_id: str,
    body: AgentPauseRequest,
    session: AsyncSession = Depends(get_db_session),
    scheduler: HeartbeatScheduler = Depends(_get_scheduler),
    scope: AgentScope = Depends(manage_scope),
    _user=Depends(get_current_user),
) -> HeartbeatConfigResponse:
    """Pause an agent's heartbeat (GH#6476).

    Transitions status to PAUSED, cancels the scheduler loop, and records
    who paused it and why.  Does not affect TERMINATED agents.  An automatic
    pause stays one: pausing an agent that is in error under it puts the agent
    back under that pause (#8734).
    """
    state = await _get_or_create_state(session, agent_id, for_update=True)  # one request per transition (#21375)
    if state.status == HeartbeatStatus.TERMINATED.value:
        raise HTTPException(status_code=409, detail="Agent is terminated; cannot pause")
    if state.status == HeartbeatStatus.PAUSED.value:
        return await _state_response(session, state, scope)
    # The verified caller is the only actor; body.paused_by is never trusted (#21136).
    actor = _actor_id(_user)
    kept = holds_automatic_pause(state)
    changes = (
        reinstate_pause_changes(state) if kept else halt_changes(state, HeartbeatStatus.PAUSED, actor, body.reason)
    )
    control = Control(AuditAction.AGENT_PAUSE, agent_id, actor, changes, body.reason)
    await apply_control(session, state, control, lambda: scheduler.disable_agent(agent_id))
    logger.info("Agent %s paused by %s: %s", agent_id, actor, body.reason)
    return await _state_response(session, state, scope)


def _require_resumable(state: AgentRuntimeState) -> None:
    """Raise 409 unless the agent is PAUSED."""
    if state.status == HeartbeatStatus.TERMINATED.value:
        raise HTTPException(status_code=409, detail="Agent is terminated; cannot resume")
    if state.status != HeartbeatStatus.PAUSED.value:
        raise HTTPException(status_code=409, detail=f"Agent is not paused (status={state.status})")


@router.post("/{agent_id}/resume", response_model=HeartbeatConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="resume_agent",
    error_code_prefix="HEARTBEAT",
)
async def resume_agent(
    agent_id: str,
    body: AgentResumeRequest,
    session: AsyncSession = Depends(get_db_session),
    scheduler: HeartbeatScheduler = Depends(_get_scheduler),
    scope: AgentScope = Depends(manage_scope),
    _user=Depends(get_current_user),
) -> HeartbeatConfigResponse:
    """Resume a paused agent's heartbeat (GH#6476, GH#8734).

    Transitions PAUSED → ACTIVE, or → DISABLED when the heartbeat was off before
    the pause (#24484).  An automatic pause (one no person made, such as
    a budget's) asks for approval before it ends: admins resume immediately;
    non-admins receive HTTP 202 with the approval_id of a request in the approval
    queue, and the agent resumes when an admin approves it (GH#8734).
    User-paused agents can be resumed by an owner/admin of the agent's company (#21376).
    DISABLED and TERMINATED agents are not affected — use PUT /config instead.
    """
    state = await _get_or_create_state(session, agent_id, for_update=True)
    _require_resumable(state)
    if _must_ask_before_resume(state, _user):
        return await queue_resume_request(session, state, _claims_of(_user))  # type: ignore[return-value]
    # No resumer column on the row (would need a migration); the audit rows name the caller.
    resumer = _actor_id(_user)
    pause_id = automatic_pause_id(state)
    await apply_resume(session, state, scheduler, resumer)
    response = await _state_response(session, state, scope)  # first: a failed withdrawal expires the row
    await withdraw_resume_request(session, agent_id, pause_id, resumer)
    return response


@router.post("/{agent_id}/terminate", response_model=HeartbeatConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="terminate_agent",
    error_code_prefix="HEARTBEAT",
)
async def terminate_agent(
    agent_id: str,
    body: AgentTerminateRequest,
    session: AsyncSession = Depends(get_db_session),
    scheduler: HeartbeatScheduler = Depends(_get_scheduler),
    scope: AgentScope = Depends(manage_scope),
    _user=Depends(get_current_user),
) -> HeartbeatConfigResponse:
    """Permanently terminate an agent's heartbeat (GH#6476).

    Transitions status to TERMINATED, stops the scheduler loop, and records the
    reason.  Terminated agents cannot be re-enabled via any endpoint.
    """
    state = await _get_or_create_state(session, agent_id, for_update=True)  # one request per transition (#21375)
    if state.status == HeartbeatStatus.TERMINATED.value:
        return await _state_response(session, state, scope)
    actor = _actor_id(_user)
    changes = halt_changes(state, HeartbeatStatus.TERMINATED, actor, body.reason)
    control = Control(AuditAction.AGENT_TERMINATE, agent_id, actor, changes, body.reason)
    await apply_control(session, state, control, lambda: scheduler.disable_agent(agent_id))
    logger.info("Agent %s terminated: %s", agent_id, body.reason)
    return await _state_response(session, state, scope)


@router.post("/{agent_id}/error", response_model=HeartbeatConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="set_agent_error",
    error_code_prefix="HEARTBEAT",
)
async def set_agent_error(
    agent_id: str,
    body: AgentErrorRequest,
    session: AsyncSession = Depends(get_db_session),
    scheduler: HeartbeatScheduler = Depends(_get_scheduler),
    scope: AgentScope = Depends(manage_scope),
) -> HeartbeatConfigResponse:
    """Transition an agent to ERROR status (MVA-1411).

    Suspends heartbeat execution and records error metadata.  The agent stays
    in ERROR until recovered via POST /{agent_id}/recover.  A paused agent keeps
    its pause; the record of a pause that is over is cleared.  TERMINATED agents
    are not affected.
    """
    state = await _get_or_create_state(session, agent_id, for_update=True)
    if state.status == HeartbeatStatus.TERMINATED.value:
        raise HTTPException(status_code=409, detail="Agent is terminated; cannot set error state")
    if state.status == HeartbeatStatus.ERROR.value:
        return await _state_response(session, state, scope)
    if state.status != HeartbeatStatus.PAUSED.value:
        state.paused_reason = state.paused_at = state.paused_by = None
        state.control_id = new_control_id()
    state.pre_pause_status = status_before_stop(state)
    state.status = HeartbeatStatus.ERROR.value
    state.error_detail = body.error_detail
    state.error_at = now_utc()
    state.error_code = body.error_code
    await session.commit()
    await session.refresh(state)
    await scheduler.disable_agent(agent_id)
    logger.info("Agent %s entered error state: code=%s detail=%s", agent_id, state.error_code, state.error_detail)
    return await _state_response(session, state, scope)


@router.post("/{agent_id}/recover", response_model=HeartbeatConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="recover_agent",
    error_code_prefix="HEARTBEAT",
)
async def recover_agent(
    agent_id: str,
    body: AgentRecoverRequest,
    session: AsyncSession = Depends(get_db_session),
    scheduler: HeartbeatScheduler = Depends(_get_scheduler),
    scope: AgentScope = Depends(manage_scope),
    _user=Depends(get_current_user),
) -> HeartbeatConfigResponse:
    """Recover an agent from ERROR status back to ACTIVE (MVA-1411).

    Clears error metadata and re-enables the heartbeat loop; an agent whose
    heartbeat was off before goes back to DISABLED (#24484).  Only valid for
    ERROR-state agents; raises 409 for any other status.  An agent in error under
    an automatic pause goes back to PAUSED for a non-admin: that pause asks for
    approval before it ends, through POST /{agent_id}/resume (#8734).
    """
    state = await _get_or_create_state(session, agent_id, for_update=True)
    if state.status != HeartbeatStatus.ERROR.value:
        raise HTTPException(status_code=409, detail=f"Agent is not in error state (status={state.status})")
    still_paused = _must_ask_before_resume(state, _user)
    ended = None if still_paused else automatic_pause_id(state)
    ended_by = _actor_id(_user) if ended else ""  # before the change: a caller without an id changes nothing
    for column, value in (reinstate_pause_changes(state) if still_paused else resume_changes(state)).items():
        setattr(state, column, value)
    state.error_detail = None
    state.error_at = None
    state.error_code = None
    await session.commit()
    await session.refresh(state)
    await start_if_active(scheduler, state)
    logger.info("Agent %s recovered from error state to %s", agent_id, state.status)
    response = await _state_response(session, state, scope)
    await withdraw_resume_request(session, agent_id, ended, ended_by)
    return response


async def _paused_by_name(session: AsyncSession, paused_by: str | None) -> str | None:
    """The display name of the user whose principal id is ``paused_by``, or None (#21136).

    None for no actor, an automatic pause, a legacy free-text actor, or an unknown user; the
    client then shows the system label or the raw value.
    """
    try:
        user_id = uuid.UUID(paused_by or "")
    except ValueError:
        return None
    return await display_name_of(session, user_id)


async def _state_response(
    session: AsyncSession, state: AgentRuntimeState, scope: AgentScope
) -> HeartbeatConfigResponse:
    """The response for ``state``; the actor's display name only for a caller who may see that user (#21136, #21376)."""
    name = None
    if await may_see_user(session, scope, state.paused_by):
        name = await _paused_by_name(session, state.paused_by)
    return _state_to_response(state, name)
