# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The heartbeat controls when another scheduler runs the agents (#24484).

The routes under ``/api/heartbeat`` change an agent's state and ask a ``HeartbeatScheduler`` for a run. When another
scheduler is the one that runs agents, they get a :class:`DelegatedHeartbeat`: it owns no loop, so enabling or
disabling an agent only changes its state, and it hands each requested run to that scheduler.
"""

import uuid
from typing import Any, Dict, Protocol, Tuple

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from models.heartbeat import AgentWakeupRequest, HeartbeatStatus
from services.heartbeat_scheduler import NOT_ACTIVE, HeartbeatScheduler, _consume_top_wakeup, _find_state

logger = get_logger(__name__)

NOT_RUNNABLE = "Agent cannot be run: the scheduler that runs agents does not know it"


class AgentRunner(Protocol):
    """The scheduler that runs the agents. It is handed in at startup, so nothing here imports it."""

    async def trigger_manual(self, session: AsyncSession, agent_id: str) -> Tuple[Any, Dict[str, Any]]:
        """Add one run to *session*; the run and the agent's settings. ``ValueError`` when the agent may not run."""

    def dispatch_run(self, agent: Dict[str, Any], run_id: uuid.UUID, context: Dict[str, Any] | None = None) -> None:
        """Start the run; call it after the commit."""


def _run_context(request: AgentWakeupRequest | None) -> Dict[str, Any]:
    """What a wakeup request tells the run: only its task. Its other keys are the caller's own and steer no run."""
    context: Any = request.context if request else None
    task_id = (context or {}).get("task_id")
    return {"task_id": str(task_id)} if task_id else {}


class DelegatedHeartbeat(HeartbeatScheduler):
    """A ``HeartbeatScheduler`` without loops: *runner* makes and starts every run."""

    def __init__(self, session_factory: async_sessionmaker, runner: AgentRunner) -> None:
        super().__init__(session_factory)
        self._runner = runner

    async def start(self) -> None:
        """Refused: two schedulers would run the same agents."""
        raise RuntimeError("another scheduler runs the agents; this one has no loop to start")

    async def trigger_now(self, agent_id: str) -> str | None:
        """Start one run of an ACTIVE agent; else the reason, and nothing is written.

        The run takes the first pending wakeup request with it, as every heartbeat run does. The state row stays
        locked until the run is committed, so a pause either comes first and is seen, or waits for it.
        """
        async with self._session_factory() as session:
            state = await _find_state(session, agent_id, for_update=True)
            if state is None or state.status != HeartbeatStatus.ACTIVE.value:
                return NOT_ACTIVE
            try:
                run, agent = await self._runner.trigger_manual(session, agent_id)
            except ValueError as exc:
                logger.info("Agent %s was not run: %s", agent_id, describe_failure(exc))
                return getattr(exc, "public_detail", None) or NOT_RUNNABLE
            run_id, request = run.id, await _consume_top_wakeup(session, agent_id)
            if request is not None:
                request.consumed_by_run_id = run_id
            context = _run_context(request)
            await session.commit()
        self._runner.dispatch_run(agent, run_id, context)
        return None

    async def wakeup(
        self,
        agent_id: str,
        context: Dict[str, Any] | None = None,
        priority: int = 0,
        reason: str | None = None,
    ) -> str:
        """Store the request, then start a run for it; it stays pending when the agent may not run now."""
        request_id = await super().wakeup(agent_id, context, priority, reason)
        try:
            refusal = await self.trigger_now(agent_id)
        except Exception as exc:  # noqa: BLE001 -- the request is stored; the next run takes it
            logger.error("No run was started for wakeup request %s: %s", request_id, describe_failure(exc))
        else:
            if refusal is not None:
                logger.info("Wakeup request %s stays pending: %s", request_id, refusal)
        return request_id


__all__ = ["AgentRunner", "DelegatedHeartbeat", "NOT_RUNNABLE"]
