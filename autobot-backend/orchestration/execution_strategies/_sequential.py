# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sequential execution strategy (GH #6830).

Moved from enhanced_orchestration.execution_strategies._sequential to
orchestration.execution_strategies._sequential (issue #10666 B3).
"""

import asyncio
from typing import Any, Callable, Dict, List

from autobot_shared.logging_manager import get_logger
from exceptions import WorkflowValidationError

from ..plan_dependencies import UNREADABLE_DEPENDENCIES, in_listed_dependency_order
from ..types import AgentTask, WorkflowPlan
from ._base import BaseExecutionStrategy

logger = get_logger(__name__)


class SequentialStrategy(BaseExecutionStrategy):
    """Execute tasks sequentially, respecting dependencies."""

    def __init__(
        self,
        execute_single_task: Callable,
        max_parallel_tasks: int,
        resource_semaphore: asyncio.Semaphore,
        topological_sort_tasks: Callable,
        dependencies_met: Callable,
    ) -> None:
        super().__init__(execute_single_task, max_parallel_tasks, resource_semaphore)
        self._topological_sort_tasks = topological_sort_tasks
        self._dependencies_met = dependencies_met

    async def execute(self, plan: WorkflowPlan) -> Dict[str, Any]:
        """Execute tasks sequentially"""
        results = {}

        # Sort tasks by dependencies and priority; refuse an unschedulable plan before any task runs
        sorted_tasks = self._topological_sort_tasks(plan.tasks, plan.dependencies_graph)
        if plan.metadata.get(UNREADABLE_DEPENDENCIES):
            # What the planner meant is unknown, so its listing is the order, not priority (#17979)
            sorted_tasks = in_listed_dependency_order(plan.tasks)
        self._reject_unknown_dependencies(sorted_tasks)

        for task in sorted_tasks:
            logger.info("Executing task %s (%s)", task.task_id, task.agent_type)

            try:
                await self._wait_for_dependencies(task, results)
            except RuntimeError as exc:
                result = task.to_failed_result(str(exc))
                results[task.task_id] = result
                if self._is_required_failure(task, result):
                    logger.error("Required task %s blocked by failed dep, stopping", task.task_id)
                    break
                continue

            result = await self._safe_execute(task, results)
            results[task.task_id] = result

            if self._is_required_failure(task, result):
                logger.error("Required task %s failed, stopping workflow", task.task_id)
                break

        return results

    @staticmethod
    def _reject_unknown_dependencies(tasks: List[AgentTask]) -> None:
        """Raise before any task runs when one depends on a task outside the workflow: no result is lost (#23252)."""
        known = {task.task_id for task in tasks}
        for task in tasks:
            missing = [dep for dep in task.dependencies if dep not in known]
            if missing:
                raise WorkflowValidationError(
                    f"Task {task.task_id} depends on {missing[0]}, which is not in the workflow"
                )

    async def _wait_for_dependencies(self, task: AgentTask, results: Dict[str, Any]) -> None:
        """Check the task's dependencies, raising instead of waiting on one that can never finish.

        Tasks run in dependency order, so every dependency scheduled earlier already has
        a result. A dependency that failed raises RuntimeError (the task is recorded as
        failed); one with no result was never scheduled earlier, or is not in the
        workflow, and raises WorkflowValidationError (#23252).
        """
        if self._dependencies_met(task, results):
            return
        failed = [dep for dep in task.dependencies if dep in results and results[dep].get("status") != "completed"]
        if failed:
            status = results[failed[0]].get("status")
            raise RuntimeError(f"Task {task.task_id} cannot run: dependency {failed[0]} is terminal (status={status})")
        missing = [dep for dep in task.dependencies if dep not in results]
        raise WorkflowValidationError(
            f"Task {task.task_id} depends on {missing[0]}, which is not scheduled before it or not in the workflow"
        )
