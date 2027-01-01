# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Parallel execution strategy (GH #6830).

Moved from enhanced_orchestration.execution_strategies._parallel to
orchestration.execution_strategies._parallel (issue #10666 B3).
"""

import asyncio
import json
from typing import Any, Callable, Dict

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import SUBAGENT_REFLECTION_ENABLED

from ..types import WorkflowPlan
from ._base import BaseExecutionStrategy

logger = get_logger(__name__)


def _get_subagent_dispatcher():
    """Lazy import of SubagentDispatcher to avoid circular imports at module load.

    Exposed as a module-level function so tests can patch it.
    """
    from orchestration.subagent_dispatcher import SubagentDispatchTask, get_subagent_dispatcher  # noqa: PLC0415

    return SubagentDispatchTask, get_subagent_dispatcher()


class ParallelStrategy(BaseExecutionStrategy):
    """Execute independent tasks in parallel, respecting resource limits."""

    def __init__(
        self,
        execute_single_task: Callable,
        max_parallel_tasks: int,
        resource_semaphore: asyncio.Semaphore,
        dependencies_met: Callable,
    ) -> None:
        super().__init__(execute_single_task, max_parallel_tasks, resource_semaphore)
        self._dependencies_met = dependencies_met

    async def execute(self, plan: WorkflowPlan) -> Dict[str, Any]:
        """Execute independent tasks in parallel.

        When AUTOBOT_SUBAGENT_REFLECTION_ENABLED=true, routes the ready batch
        through SubagentDispatcher so each task gets a score-and-revise reflection
        pass after execution (#10602).  The existing asyncio.create_task path is
        used when the flag is off (default) — zero overhead.
        """
        results: Dict[str, Any] = {}
        running_tasks: list = []
        try:
            await self._run_as_tasks_become_ready(plan, results, running_tasks)
        finally:
            await self._cancel_and_collect([future for _, future in running_tasks])
        return results

    async def _run_as_tasks_become_ready(
        self, plan: WorkflowPlan, results: Dict[str, Any], running_tasks: list
    ) -> None:
        """Start ready tasks up to the limit; *running_tasks* holds those not yet collected."""
        pending_tasks = list(plan.tasks)

        while pending_tasks or running_tasks:
            # Start as many ready tasks as the limit has room for; the rest stay pending (#24510)
            room = self.max_parallel_tasks - len(running_tasks)
            startable = [t for t in pending_tasks if self._dependencies_met(t, results)][:room]
            for task in startable:
                pending_tasks.remove(task)

            if startable and SUBAGENT_REFLECTION_ENABLED:
                batch_results = await self._execute_batch_with_reflection(startable, results)
                results.update(batch_results)
            else:
                for task in startable:
                    logger.info("Starting parallel task %s", task.task_id)
                    task_future = asyncio.create_task(self._safe_execute(task, results))
                    running_tasks.append((task, task_future))

            # Wait for any task to complete
            if running_tasks:
                done, _ = await asyncio.wait(
                    [future for _, future in running_tasks],
                    return_when=asyncio.FIRST_COMPLETED,
                )

                # Process completed tasks
                for task, future in running_tasks[:]:
                    if future in done:
                        result = await future
                        results[task.task_id] = result
                        running_tasks.remove((task, future))
                        logger.info("Completed parallel task %s", task.task_id)
            elif pending_tasks and not startable:
                # No running tasks but pending remain — dependency deadlock (#6420)
                logger.error(
                    "Dependency deadlock: %d tasks unresolvable, failing them",
                    len(pending_tasks),
                )
                for task in pending_tasks:
                    results[task.task_id] = task.to_not_run_result("Dependency deadlock")
                break

    async def _execute_batch_with_reflection(self, tasks: list, ctx: Dict[str, Any]) -> Dict[str, Any]:
        """Run a batch of tasks through SubagentDispatcher with reflection (#10602).

        Wires get_subagent_dispatcher() into the parallel hot path so enable_reflection
        is actually set.  Falls back to direct _safe_execute on any dispatcher error.
        """
        try:
            SubagentDispatchTask, dispatcher = _get_subagent_dispatcher()
            produced: Dict[str, Any] = {}

            async def run(task):
                produced[task.task_id] = await self._safe_execute(task, ctx)
                return produced[task.task_id]

            subtasks = [
                SubagentDispatchTask(
                    task_id=t.task_id,
                    func=run,
                    args=(t,),
                    timeout=getattr(t, "timeout", 300),
                    enable_reflection=True,
                    task_description=getattr(t, "description", t.task_id),
                )
                for t in tasks
            ]
            batch_results = await dispatcher.spawn_parallel_tasks(subtasks, max_parallel=self.max_parallel_tasks)
            logger.info("SubagentDispatcher(reflection=True) finished %d tasks", len(tasks))
            return {
                t.task_id: self._as_result(t, batch_results.get(t.task_id, {}), produced.get(t.task_id, {}))
                for t in tasks
            }
        except Exception as exc:
            logger.warning("SubagentDispatcher batch failed, falling back to direct execute: %s", exc)
            fallback: Dict[str, Any] = {}
            for t in tasks:
                fallback[t.task_id] = await self._safe_execute(t, ctx)
            return fallback

    @staticmethod
    def _as_result(task: Any, value: Any, produced: Dict[str, Any]) -> Dict[str, Any]:
        """A batch's *value* as a result: reflection may answer text, the gather an exception (#24510).

        Later passes read ``status`` from every result. *produced* is what the
        task itself returned, before reflection.
        """
        if isinstance(value, dict):
            return value
        if isinstance(value, BaseException):
            logger.warning("Task %s did not finish in its batch: %r", task.task_id, value)
            return task.to_failed_result(f"Task did not finish: {type(value).__name__}")
        # A revision that could not be made hands its input text back
        if value == json.dumps(produced, default=str):
            return produced
        return {**produced, "output": value}
