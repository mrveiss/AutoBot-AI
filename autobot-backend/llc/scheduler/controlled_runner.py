# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the agent controls under ``/api/heartbeat`` need of the scheduler (#24484).

Beside ``trigger_manual`` and ``dispatch_run``: whether an agent is busy or has to wait, and one step after each poll,
handed in at startup, so that nothing here imports the controls. Sits beside the scheduler,
which is at its size ceiling.
"""

from typing import Awaitable, Callable, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure

from .run_status import active_run, claims_back_off, rate_limit_is_open

logger = get_logger(__name__)


class ControlledRunner:
    """Mixed into ``LLCHeartbeatScheduler``."""

    _after_poll: Optional[Callable[[], Awaitable[None]]] = None

    def after_each_poll(self, step: Callable[[], Awaitable[None]]) -> None:
        """Await *step* after each poll of the schedule; a second call replaces the first."""
        self._after_poll = step

    async def _run_after_poll(self) -> None:
        """Never raises: a step that fails is logged, and the next poll runs it again."""
        if self._after_poll is None:
            return
        try:
            await self._after_poll()
        except Exception as exc:
            logger.error("The step after the heartbeat poll failed: %s", describe_failure(exc))

    async def is_busy(self, session: AsyncSession, agent_id: str) -> bool:
        """Whether the agent has a live QUEUED or RUNNING run."""
        return await active_run(session, agent_id) is not None

    async def waits_for_provider(self, session: AsyncSession, agent_id: str) -> bool:
        """Whether the agent's provider asked it to wait and that time is not over."""
        return await rate_limit_is_open(session, agent_id)

    async def backs_off(self, session: AsyncSession, agent_id: str) -> bool:
        """Whether the agent has to wait, after runs that failed before they started."""
        return await claims_back_off(session, agent_id)


__all__ = ["ControlledRunner"]
