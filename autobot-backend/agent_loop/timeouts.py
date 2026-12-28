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

What each budget bounds, and what an overrun does:

* ``iteration_timeout_ms`` bounds the *active* time of one iteration. Human waits (the approval gate
  and ``ask_human``) are excluded: ``await_human`` stops the clock while a person
  decides and restarts it with the remaining time, so a slow human never fails the task. An overrun
  raises ``AgentLoopTimeout`` *inside* ``_run_iteration``, so it takes the same path as any other
  iteration error (``_handle_iteration_error``, ``context.add_error``, ``IterationResult.error``).
  ``TimeoutError`` classifies as a retryable LOW error, so it is NOT fatal: it spends the
  ``max_consecutive_errors`` retry budget and the next iteration runs. Only the retry budget or the
  total budget ends the task.
* ``tool_timeout_ms`` bounds one sequential tool call; an overrun becomes that tool's error result
  (``tool_timeout_message``, the same wording the parallel executor uses) and the loop continues.
* ``total_task_timeout_ms`` bounds the wall clock of the whole task, human waits included: planning, the
  iteration loop and finalisation (``AgentLoop._plan_run_finalize``), for a new and for a resumed run. It is the
  fatal budget: ``run_task`` and ``resume_run`` mark the run FAILED and re-raise; failure reporting and terminal
  cleanup run outside the scope.
"""

import asyncio
import functools
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, TypeVar

from agent_loop.types import AgentLoopConfig
from autobot_shared.logging_manager import get_logger
from autobot_shared.tool_timeouts import tool_timeout_message

logger = get_logger(__name__)

T = TypeVar("T")


class AgentLoopTimeout(TimeoutError):
    """An agent-loop time budget ran out; ``budget`` names which one."""

    def __init__(self, budget: str, limit_ms: int, detail: str = "") -> None:
        self.budget = budget
        self.limit_ms = limit_ms
        suffix = f" ({detail})" if detail else ""
        super().__init__(f"agent loop {budget} budget of {limit_ms}ms exceeded{suffix}")


class _IterationScope:
    """The running iteration's deadline, pausable while a human decides."""

    def __init__(self, scope: asyncio.Timeout) -> None:
        self._scope = scope
        self._waiting = 0
        self._remaining: float | None = None
        self.closed = False

    def pause(self) -> bool:
        """Count a human wait; False when the scope already exited (a late child wait has nothing to pause)."""
        if self.closed:
            return False
        if self._waiting == 0:
            when = self._scope.when()
            self._remaining = None if when is None else max(when - asyncio.get_running_loop().time(), 0.0)
            self._scope.reschedule(None)
        self._waiting += 1
        return True

    def resume(self, counted: bool = True) -> None:
        if not counted:  # pause() skipped this wait, so there is nothing to decrement
            return
        self._waiting -= 1
        if self.closed:  # the scope already exited; a late child wait has no deadline left to restore
            return
        if self._waiting == 0 and self._remaining is not None:
            self._scope.reschedule(asyncio.get_running_loop().time() + self._remaining)


_iteration_scope: ContextVar[_IterationScope | None] = ContextVar("agent_loop_iteration_scope", default=None)


def pauses_iteration_budget(fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
    """Exclude *fn*'s wall time from ``iteration_timeout_ms`` (a human is answering).

    A no-op outside an iteration. Concurrent waits share one pause; the clock restarts with the time
    that was left when the first wait began.
    """

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> T:
        scope = _iteration_scope.get()
        if scope is None:
            return await fn(*args, **kwargs)
        counted = scope.pause()
        try:
            return await fn(*args, **kwargs)
        finally:
            scope.resume(counted)

    return wrapper


@pauses_iteration_budget
async def await_human(aw: Awaitable[T]) -> T:
    """Await *aw* (a person's answer or approval) with the iteration clock stopped.

    Only the wait itself is excluded: publishing the question, checkpointing it, the Slack notice and the
    cleanup after the answer run inside the active iteration budget.
    """
    return await aw


async def _bounded(aw: Awaitable[T], budget: str, limit_ms: int, detail: str = "", pausable: bool = False) -> T:
    """Await *aw* for at most *limit_ms*; cancel it and raise ``AgentLoopTimeout`` after.

    Only this scope's own expiry becomes ``AgentLoopTimeout``: an outer cancel stays
    ``CancelledError`` and an inner ``AgentLoopTimeout`` propagates unrelabelled.
    """
    try:
        async with asyncio.timeout(limit_ms / 1000) as scope:
            iteration = _IterationScope(scope) if pausable else None
            token = _iteration_scope.set(iteration) if iteration else None
            try:
                return await aw
            finally:
                if iteration is not None:
                    iteration.closed = True
                if token is not None:
                    _iteration_scope.reset(token)
    except TimeoutError as exc:
        if not scope.expired():
            raise
        logger.warning("AgentLoop: %s budget of %dms exceeded %s", budget, limit_ms, detail)
        raise AgentLoopTimeout(budget, limit_ms, detail) from exc


async def bounded_iteration(aw: Awaitable[T], config: AgentLoopConfig) -> T:
    """Apply ``config.iteration_timeout_ms`` to one loop iteration, excluding human waits."""
    return await _bounded(aw, "iteration", config.iteration_timeout_ms, pausable=True)


async def bounded_task(aw: Awaitable[T], config: AgentLoopConfig) -> T:
    """Apply ``config.total_task_timeout_ms`` to the whole iteration loop of a task."""
    return await _bounded(aw, "total_task", config.total_task_timeout_ms)


async def bounded_tool(aw: Awaitable[Any], config: AgentLoopConfig, tool_name: str) -> Any:
    """Apply ``config.tool_timeout_ms`` to one sequentially dispatched tool call."""
    return await _bounded(aw, "tool", config.tool_timeout_ms, f"tool={tool_name}")


async def dispatch_tool_result(aw: Awaitable[Any], config: AgentLoopConfig, tool_name: str) -> Any:
    """One sequential tool call's outcome: its result, or an ``{"error": ...}`` result.

    A timeout reports its cause with the parallel executor's wording; any other failure stays generic.
    """
    try:
        return await bounded_tool(aw, config, tool_name)
    except AgentLoopTimeout:
        return {"error": tool_timeout_message(tool_name, config.tool_timeout_ms)}
    except Exception as e:
        logger.error("Tool %s execution failed: %s", tool_name, e)
        return {"error": "Tool execution failed"}
