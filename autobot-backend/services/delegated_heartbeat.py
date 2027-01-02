# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The heartbeat controls when another scheduler runs the agents (#24484).

The routes under ``/api/heartbeat`` change an agent's state and ask a ``HeartbeatScheduler`` for a run. When another
scheduler is the one that runs agents, they get a :class:`DelegatedHeartbeat`: it owns no loop, so enabling or
disabling an agent only changes its state, and it hands each requested run to that scheduler. A wakeup request that
cannot start a run at once stays pending; that scheduler's own poll offers it again (:meth:`start_pending`).
"""

import uuid
from typing import Any, Awaitable, Callable, Dict, Protocol, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from models.agent_org import AgentOrgNode
from models.heartbeat import AgentRuntimeState, AgentWakeupRequest, HeartbeatStatus
from services.heartbeat_scheduler import AGENT_TERMINATED, NOT_ACTIVE, HeartbeatScheduler, _find_state, _next_wakeup

logger = get_logger(__name__)

NOT_RUNNABLE = "Agent cannot be run: the scheduler that runs agents does not know it"
BUSY = "Agent is already running, so it cannot be run now"
NOTHING_PENDING = "no wakeup request is pending"
BACKING_OFF = "its last runs failed before they started"
RATE_LIMITED = "The provider asked this agent to wait, so it cannot be run yet"


class AgentRunner(Protocol):
    """The scheduler that runs the agents. It is handed in at startup, so nothing here imports it."""

    async def is_busy(self, session: AsyncSession, agent_id: str) -> bool:
        """Whether the agent has a run that waits or is in progress."""

    async def waits_for_provider(self, session: AsyncSession, agent_id: str) -> bool:
        """Whether the agent's provider asked it to wait and that time is not over."""

    async def backs_off(self, session: AsyncSession, agent_id: str) -> bool:
        """Whether the agent has to wait, after runs that failed before they started."""

    async def trigger_manual(self, session: AsyncSession, agent_id: str) -> Tuple[Any, Dict[str, Any]]:
        """Add one run to *session*; the run and the agent's settings. ``ValueError`` when the agent may not run."""

    def dispatch_run(self, agent: Dict[str, Any], run_id: uuid.UUID, context: Dict[str, Any] | None = None) -> None:
        """Start the run; call it after the commit."""

    def after_each_poll(self, step: Callable[[], Awaitable[None]]) -> None:
        """Await *step* after each poll of the scheduler."""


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
        """Start one run of an ACTIVE agent that is not busy; else the reason, and nothing is written.

        The run is for the next pending wakeup request, if there is one.
        """
        return await self._start_run_for(agent_id)

    async def start_pending(self) -> None:
        """Start a run for the next pending request of each ACTIVE agent; the runner awaits this after each poll.

        An agent that is not in the organisation has no runner, so its requests are not asked for again.
        """
        pending = (
            select(AgentWakeupRequest.id)
            .where(AgentWakeupRequest.agent_id == AgentRuntimeState.agent_id, AgentWakeupRequest.consumed_at.is_(None))
            .exists()
        )
        waiting = (
            select(AgentRuntimeState.agent_id)
            .join(AgentOrgNode, AgentOrgNode.agent_id == AgentRuntimeState.agent_id)
            .where(AgentRuntimeState.status == HeartbeatStatus.ACTIVE.value, pending)
        )
        async with self._session_factory() as session:
            agent_ids = (await session.execute(waiting)).scalars().all()
        for agent_id in agent_ids:
            await self._start_next_pending(agent_id)

    async def wakeup_refusal(self, agent_id: str) -> str | None:
        """Also an agent the runner does not know, or that its organisation terminated: its request would never run."""
        async with self._session_factory() as session:
            nodes = await session.execute(select(AgentOrgNode.status).where(AgentOrgNode.agent_id == agent_id))
            statuses = set(nodes.scalars())
        if not statuses:
            return NOT_RUNNABLE
        if statuses == {HeartbeatStatus.TERMINATED.value}:  # the same word as ``LLCAgentStatus.TERMINATED``
            return AGENT_TERMINATED
        return await super().wakeup_refusal(agent_id)

    async def wakeup(
        self,
        agent_id: str,
        context: Dict[str, Any] | None = None,
        priority: int = 0,
        reason: str | None = None,
    ) -> str:
        """Store the request and try to start a run for it; if none can start now, ``start_pending`` tries again."""
        request_id = await super().wakeup(agent_id, context, priority, reason)
        await self._start_next_pending(agent_id)
        return request_id

    async def _start_next_pending(self, agent_id: str) -> None:
        """Start a run for the agent's next pending request. Never raises: a request that is not started is kept."""
        try:
            refusal = await self._start_run_for(agent_id, only_pending=True)
        except Exception as exc:  # noqa: BLE001 -- one agent's failure must not stop the others
            logger.error("No run was started for the wakeup of agent %s: %s", agent_id, describe_failure(exc))
        else:
            if refusal is not None:
                logger.debug("No run was started for the wakeup of agent %s: %s", agent_id, refusal)

    async def _start_run_for(self, agent_id: str, *, only_pending: bool = False) -> str | None:
        """Start one run, or return why not.

        *only_pending* is the start that nobody waits for: it needs a request, does not wait for a locked state row
        (the poll that calls it is the only one), and waits after runs that failed before they started. The wait a
        provider asked for holds for every start.

        The state row stays locked until the run is committed: a pause either comes first and is seen, or waits for
        it, and a second call sees the first one's run. The request only names its run here. The claim that makes the
        run RUNNING is the runner's, and marks it consumed, so a run that never starts leaves it pending.
        """
        async with self._session_factory() as session:
            state = await _find_state(session, agent_id, for_update=True, skip_locked=only_pending)
            if state is None or state.status != HeartbeatStatus.ACTIVE.value:
                return NOT_ACTIVE
            if await self._runner.is_busy(session, agent_id):
                return BUSY
            request = await _next_wakeup(session, agent_id)
            if request is None and only_pending:
                return NOTHING_PENDING
            if await self._runner.waits_for_provider(session, agent_id):
                return RATE_LIMITED
            if only_pending and await self._runner.backs_off(session, agent_id):
                return BACKING_OFF
            try:
                run, agent = await self._runner.trigger_manual(session, agent_id)
            except ValueError as exc:
                logger.debug("Agent %s was not run: %s", agent_id, describe_failure(exc))
                return getattr(exc, "public_detail", None) or NOT_RUNNABLE
            run_id, context = run.id, _run_context(request)
            if request is not None:
                request.consumed_by_run_id = run_id
                run.context_snapshot = context  # a resume after a rate limit reads it
            await session.commit()
        self._runner.dispatch_run(agent, run_id, context)
        return None


__all__ = ["AgentRunner", "BUSY", "DelegatedHeartbeat", "NOT_RUNNABLE", "RATE_LIMITED"]
