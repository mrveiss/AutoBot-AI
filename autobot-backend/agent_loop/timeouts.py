# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Enforcement of the three ``AgentLoopConfig`` time budgets (#17469).

``iteration_timeout_ms``, ``tool_timeout_ms`` and ``total_task_timeout_ms`` were declared and read
by nothing. Each is now applied here with one ``asyncio.wait_for`` shape, so there is a single
implementation and ``loop.py`` only carries the call sites.

Where a budget is already enforced elsewhere this module does not duplicate it:

* the parallel path's per-call and per-group budgets are enforced by
  ``tools/parallel/executor.py`` from the same ``autobot_shared/tool_timeouts.py`` constants
  (#19729), so ``bounded_tool`` covers only the sequential fallback;
* the chat-graph turn keeps its own total budget in ``chat_workflow/turn_control.py`` (#17273),
  a different path from ``AgentLoop``.

The defaults are env-backed in ``autobot_shared/tool_timeouts.py``.
"""

import asyncio
from typing import Any, Awaitable, TypeVar

from agent_loop.types import AgentLoopConfig
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

T = TypeVar("T")


class AgentLoopTimeout(TimeoutError):
    """An agent-loop time budget ran out; ``budget`` names which one."""

    def __init__(self, budget: str, limit_ms: int, detail: str = "") -> None:
        self.budget = budget
        self.limit_ms = limit_ms
        suffix = f" ({detail})" if detail else ""
        super().__init__(f"agent loop {budget} budget of {limit_ms}ms exceeded{suffix}")


async def _bounded(aw: Awaitable[T], budget: str, limit_ms: int, detail: str = "") -> T:
    """Await *aw* for at most *limit_ms*; cancel it and raise ``AgentLoopTimeout`` after."""
    try:
        return await asyncio.wait_for(aw, timeout=limit_ms / 1000)
    except asyncio.TimeoutError as exc:
        logger.warning("AgentLoop: %s budget of %dms exceeded %s", budget, limit_ms, detail)
        raise AgentLoopTimeout(budget, limit_ms, detail) from exc


async def bounded_iteration(aw: Awaitable[T], config: AgentLoopConfig) -> T:
    """Apply ``config.iteration_timeout_ms`` to one loop iteration."""
    return await _bounded(aw, "iteration", config.iteration_timeout_ms)


async def bounded_task(aw: Awaitable[T], config: AgentLoopConfig) -> T:
    """Apply ``config.total_task_timeout_ms`` to the whole iteration loop of a task."""
    return await _bounded(aw, "total_task", config.total_task_timeout_ms)


async def bounded_tool(aw: Awaitable[Any], config: AgentLoopConfig, tool_name: str) -> Any:
    """Apply ``config.tool_timeout_ms`` to one sequentially dispatched tool call."""
    return await _bounded(aw, "tool", config.tool_timeout_ms, f"tool={tool_name}")
