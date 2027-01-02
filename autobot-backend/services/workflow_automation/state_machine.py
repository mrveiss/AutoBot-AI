# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Explicit state-machine routing for workflow automation (#1380).

Replaces implicit hardcoded step sequencing with a data-driven
``AutomationWorkflowState`` model and ``route_automation_next()`` dispatcher.  State is
persisted in Redis (keyed ``autobot:workflow:state:{id}``) and every
transition is logged to the :class:`ServiceMessageBus` for audit.

Usage::

    from services.workflow_automation.state_machine import (
        AutomationWorkflowStateMachine,
    )

    sm = AutomationWorkflowStateMachine()
    state = await sm.create(workflow_id="abc", goal="deploy app")
    state = await sm.transition(state, "executing", "browser-worker")
"""

import json
from typing import Any, Dict, List

from pydantic import BaseModel, Field

from autobot_shared.logging_manager import get_logger
from autobot_shared.message_bus import get_message_bus
from autobot_shared.models.service_message import ServiceMessage
from autobot_shared.redis_mixin import AsyncRedisClientMixin
from autobot_shared.redis_utils import decode_redis_value
from constants.redis_constants import REDIS_KEY
from constants.ttl_constants import TTL_24_HOURS
from services.workflow_automation.phases import WorkflowPhase  # noqa: F401 -- #19334

logger = get_logger(__name__)


# ------------------------------------------------------------------
# Enums & Model
# ------------------------------------------------------------------


# Default routing table: phase → service that should act next
DEFAULT_ROUTING_TABLE: Dict[str, str] = {
    "planning": "main-backend",
    "awaiting_approval": "main-backend",  # #1402
    "executing": "main-backend",
    "validating": "main-backend",
}


class AutomationWorkflowState(BaseModel):
    """Inspectable state for a single workflow execution (#1380)."""

    workflow_id: str
    goal: str = ""
    current_step: str = Field(
        default=WorkflowPhase.PLANNING.value,
        description="Current phase of the workflow.",
    )
    active_service: str = Field(
        default="main-backend",
        description="Service that should act next.",
    )
    steps_completed: List[str] = Field(default_factory=list)
    done: bool = False
    errors: List[str] = Field(default_factory=list)
    routing_table: Dict[str, str] = Field(
        default_factory=lambda: dict(DEFAULT_ROUTING_TABLE),
    )
    meta: Dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------
# Routing function
# ------------------------------------------------------------------


def route_automation_next(state: AutomationWorkflowState) -> str:
    """Determine the next service based on current workflow state.

    Returns the service name from the routing table, or ``"complete"``
    if the workflow is done / the phase is not mapped.
    """
    if state.done or state.current_step in (
        WorkflowPhase.COMPLETE.value,
        WorkflowPhase.FAILED.value,
    ):
        return "complete"
    return state.routing_table.get(state.current_step, "complete")


# ------------------------------------------------------------------
# Redis keys
# ------------------------------------------------------------------

_STATE_TTL = TTL_24_HOURS


def _state_key(workflow_id: str) -> str:
    return f"{REDIS_KEY.NAMESPACE}:workflow:state:{workflow_id}"


class WorkflowStateStoreUnavailable(RuntimeError):
    """No Redis client, so workflow state can be neither read nor saved (#15012)."""


def _apply_transition(
    state: AutomationWorkflowState,
    to_phase: str,
    active_service: str | None,
    step_id: str | None,
    error: str | None,
) -> None:
    state.current_step = to_phase
    state.active_service = active_service or route_automation_next(state)
    if step_id:
        state.steps_completed.append(step_id)
    if error:
        state.errors.append(error)
    if to_phase in (WorkflowPhase.COMPLETE.value, WorkflowPhase.FAILED.value):
        state.done = True


# ------------------------------------------------------------------
# State Machine (persistence + transitions)
# ------------------------------------------------------------------


class AutomationWorkflowStateMachine(AsyncRedisClientMixin):
    """Manages workflow state lifecycle with Redis persistence.

    Every transition is:
    1. Persisted to Redis (``autobot:workflow:state:{id}``, 24h TTL).
    2. Published to the :class:`ServiceMessageBus` as a
       ``workflow_step`` message for audit trail (#1379).
    """

    _redis_database = "main"

    # -- Create --------------------------------------------------------

    async def create(
        self,
        workflow_id: str,
        goal: str = "",
        routing_table: Dict[str, str] | None = None,
    ) -> AutomationWorkflowState:
        """Create and persist a new workflow state."""
        state = AutomationWorkflowState(
            workflow_id=workflow_id,
            goal=goal,
            current_step=WorkflowPhase.PLANNING.value,
            active_service="main-backend",
        )
        if routing_table:
            state.routing_table = routing_table

        await self._persist(state)
        await self._log_transition(state, from_phase="init", to_phase=state.current_step)
        logger.info(
            "State machine created for workflow %s (goal=%s)",
            workflow_id,
            goal[:60],
        )
        return state

    # -- Transition ----------------------------------------------------

    async def transition(
        self,
        state: AutomationWorkflowState,
        to_phase: str,
        active_service: str | None = None,
        step_id: str | None = None,
        error: str | None = None,
    ) -> AutomationWorkflowState:
        """Return *state* moved to *to_phase*, once that move is saved.

        *state* itself is not changed, so a move that could not be saved is
        never read as made (#15012).
        If *step_id* is given it is appended to ``steps_completed``.
        If *error* is given it is appended to ``errors``.
        """
        moved = state.model_copy(deep=True)
        _apply_transition(moved, to_phase, active_service, step_id, error)
        await self._persist(moved)
        await self._log_transition(moved, state.current_step, to_phase)
        return moved

    # -- Load ----------------------------------------------------------

    async def load(self, workflow_id: str) -> AutomationWorkflowState | None:
        """Load workflow state from Redis."""
        redis = await self._state_store()
        raw = await redis.get(_state_key(workflow_id))
        if raw is None:
            return None
        text = decode_redis_value(raw)
        return AutomationWorkflowState.model_validate_json(text)

    # -- Delete --------------------------------------------------------

    async def delete(self, workflow_id: str) -> None:
        """Remove workflow state from Redis."""
        redis = await self._state_store()
        await redis.delete(_state_key(workflow_id))

    # -- Internal helpers ----------------------------------------------

    async def _state_store(self) -> Any:
        redis = await self._get_redis()
        if redis is None:
            raise WorkflowStateStoreUnavailable("workflow state store is unavailable: no Redis client")
        return redis

    async def _persist(self, state: AutomationWorkflowState) -> None:
        redis = await self._state_store()
        await redis.set(
            _state_key(state.workflow_id),
            state.model_dump_json(),
            ex=_STATE_TTL,
        )

    async def _log_transition(
        self,
        state: AutomationWorkflowState,
        from_phase: str,
        to_phase: str,
    ) -> None:
        """Publish a ``workflow_step`` message to ServiceMessageBus."""
        try:
            bus = get_message_bus()
            content = json.dumps(
                {
                    "workflow_id": state.workflow_id,
                    "from_phase": from_phase,
                    "to_phase": to_phase,
                    "active_service": state.active_service,
                    "steps_completed": len(state.steps_completed),
                    "done": state.done,
                    "errors": state.errors[-1:],
                },
                default=str,
            )
            msg = ServiceMessage(
                sender="main-backend",
                receiver=state.active_service,
                msg_type="workflow_step",
                content=content,
                meta={"workflow_id": state.workflow_id},
            )
            await bus.publish(msg)
        except Exception as exc:
            logger.warning(
                "Failed to log state transition for %s: %s",
                state.workflow_id,
                exc,
            )
