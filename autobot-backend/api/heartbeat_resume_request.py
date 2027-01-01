# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An automatic pause asks for approval before it ends: the request, and the resume it carries out (#8734).

An administrator ends an automatic pause directly. Anyone else who may manage the agent queues an ordinary
approval gate, which an administrator decides::

    {"action": "agent_automatic_pause_resume", "agent_id": "...", "control_id": "...",
     "paused_by": "budget_policy:...", "paused_reason": "..."}

``control_id`` names the one pause the request is for: a later pause has another one, so an approval that comes
after the agent was resumed and paused again changes nothing. The approval resumes the agent through the same
``apply_resume`` as the routes, with the approver as actor and the requester in the audit details. A request whose
pause an administrator ended directly is withdrawn.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, NoReturn

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse

from api.approval_gates_requester import stamped_requester
from api.heartbeat_controls import apply_resume
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from models.approval import Approval, ApprovalStatus, ApprovalType
from models.heartbeat import AgentRuntimeState, HeartbeatStatus, new_control_id
from services.approval_execution import (
    ActionRefused,
    add_system_comment,
    register_post_approval_action,
    verified_decider,
)
from services.approval_gate_service import ApprovalGateService
from services.heartbeat_scheduler import HeartbeatScheduler, _find_state

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

#: The ``context["action"]`` value a resume request names.
ACTION = "agent_automatic_pause_resume"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.heartbeat_resume_request"
#: The approval notification carries the title to every client, so it does not name the agent.
TITLE = "Resume an agent that was paused automatically"
NOT_STORED_DETAIL = "The approval request could not be stored; the agent stays paused"
NOT_UNDER_THIS_PAUSE_COMMENT = (
    "Nothing was changed: the agent is no longer under the pause this request named. If it is paused, ask again."
)


async def queue_resume_request(
    session: "AsyncSession", state: AgentRuntimeState, claims: Mapping[str, Any]
) -> JSONResponse:
    """The 202 answer naming the pending request for this pause, made now when there is none yet.

    The caller holds the state row's lock, so two requests at once make one approval. A request that cannot be
    stored is a 503, and the agent stays paused.
    """
    requester = stamped_requester(claims)
    try:
        approval_id = await _pending_or_new(ApprovalGateService(session), state, requester)
    except Exception as exc:  # noqa: BLE001 -- whatever stopped it, there is no request to name in the answer
        logger.error("resume request for agent %s could not be stored: %s", state.agent_id, describe_failure(exc))
        await session.rollback()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_STORED_DETAIL) from exc
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "approval_id": approval_id,
            "status": ApprovalStatus.PENDING.value,
            "message": "The agent was paused automatically; an administrator has to approve the resume",
        },
    )


def _target(agent_id: str, control_id: uuid.UUID) -> dict[str, str]:
    """The context keys that name one pause of one agent."""
    return {"action": ACTION, "agent_id": agent_id, "control_id": str(control_id)}


async def _pending_request(service: ApprovalGateService, agent_id: str, control_id: uuid.UUID) -> Approval | None:
    """The open request for this pause, if there is one."""
    pending = await service.list_approvals(
        status=ApprovalStatus.PENDING.value,
        extra_where=tuple(
            Approval.context[key].astext == value for key, value in _target(agent_id, control_id).items()
        ),
        limit=1,
    )
    return pending[0] if pending else None


async def withdraw_resume_request(session: "AsyncSession", agent_id: str, pause_id: uuid.UUID | None, by: str) -> None:
    """Withdraw the open request for a pause that was ended directly; None means there was no automatic pause.

    The agent has already left the pause, so a failure is logged and changes nothing. It may roll the session back,
    which expires the loaded rows: a caller reads what it needs first.
    """
    if pause_id is None:
        return
    service = ApprovalGateService(session)
    try:
        if (pending := await _pending_request(service, agent_id, pause_id)) is not None:
            await service.withdraw(pending.id, by=by)
    except Exception as exc:  # noqa: BLE001 -- the resume is done; an approval of a left-over request changes nothing
        logger.error("the resume request for agent %s was not withdrawn: %s", agent_id, describe_failure(exc))
        await session.rollback()


async def _pending_or_new(service: ApprovalGateService, state: AgentRuntimeState, requester: str) -> str:
    """The id of the one pending approval for the pause *state* holds."""
    if state.control_id is None:  # a pause stored without an id gets one; the request's commit stores it
        state.control_id = new_control_id()
    if (pending := await _pending_request(service, state.agent_id, state.control_id)) is not None:
        return str(pending.id)
    approval = await service.create_approval(
        title=TITLE,
        approval_type=ApprovalType.WORKFLOW_GATE.value,
        requested_by_agent=requester,
        description=(
            f"Agent {state.agent_id} was paused automatically by {state.paused_by or 'an unnamed rule'}. "
            f"Reason: {state.paused_reason or 'none given'}. Approving resumes this agent; rejecting leaves it paused."
        ),
        context={
            **_target(state.agent_id, state.control_id),
            "paused_by": state.paused_by,
            "paused_reason": state.paused_reason,
        },
    )
    return str(approval.id)


async def _refuse_other_state(approval: Approval, session: "AsyncSession") -> NoReturn:
    """Say on the approval why nothing was resumed (the commit also frees the agent's row), then refuse."""
    await add_system_comment(approval, session, NOT_UNDER_THIS_PAUSE_COMMENT)
    raise ActionRefused(f"approval {approval.id}: the agent is not under the pause it names")


async def _reload_approval(approval: Approval, session: "AsyncSession") -> None:
    """Read the approval again after a failed resume: a rollback expires it, and the dispatcher and the route's answer
    read it next. A failure here is logged, so the caller raises the error of the resume itself."""
    try:
        await session.refresh(approval)
        await session.refresh(approval, attribute_names=["comments", "task_links"])
    except Exception as exc:  # noqa: BLE001 -- the resume's own error is the one to report
        logger.error("the approval could not be read again after a failed resume: %s", describe_failure(exc))


async def resume_approved_agent(approval: Approval, session: "AsyncSession", scheduler: HeartbeatScheduler) -> None:
    """Resume the agent of an APPROVED request, only while it is still under the pause the request names."""
    decider = verified_decider(approval)
    if decider is None or approval.status != ApprovalStatus.APPROVED.value:
        raise ActionRefused(f"approval {approval.id} is not an approved decision; nothing was resumed")
    asked: Any = approval.context or {}
    agent_id = str(asked.get("agent_id") or "")
    state = await _find_state(session, agent_id, for_update=True)
    if (
        state is None
        or state.status != HeartbeatStatus.PAUSED.value
        or str(state.control_id) != asked.get("control_id")
    ):
        await _refuse_other_state(approval, session)
    details = {"approval_id": str(approval.id), "requested_by": approval.requested_by_agent}
    try:
        await apply_resume(session, state, scheduler, str(decider), details)
    except Exception:
        await _reload_approval(approval, session)
        raise
    await add_system_comment(approval, session, f"Agent {agent_id} was resumed.")


def register_resume_request_action(get_scheduler: Callable[[], HeartbeatScheduler]) -> None:
    """Connect the request to its resume. *get_scheduler* is asked at approval time, when the scheduler is set."""

    async def _execute(approval: Approval, session: "AsyncSession") -> None:
        await resume_approved_agent(approval, session, get_scheduler())

    register_post_approval_action(ACTION, _execute, proposed_by=PROPOSED_BY, server_only=True, admin_only=True)


__all__ = [
    "ACTION",
    "PROPOSED_BY",
    "queue_resume_request",
    "register_resume_request_action",
    "resume_approved_agent",
    "withdraw_resume_request",
]
