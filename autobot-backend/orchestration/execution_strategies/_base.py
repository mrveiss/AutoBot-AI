# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Base execution strategy class and shared helpers (GH #6830).

Moved from enhanced_orchestration.execution_strategies._base to
orchestration.execution_strategies._base (issue #10666 B3).
"""

import asyncio
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, Iterable, List

from autobot_shared.logging_manager import get_logger
from exceptions import WorkflowValidationError

from ..dag_executor import WorkflowDAG
from ..types import AgentTask, WorkflowPlan

logger = get_logger(__name__)


class BaseExecutionStrategy(ABC):
    """Abstract base for execution strategies (GH #6830 refactor).

    Each strategy implements the execute() method to handle a specific
    execution pattern (sequential, parallel, pipeline, collaborative, adaptive).
    Shared helpers (_safe_execute, _is_required_failure, the dependency rules) are defined here.
    """

    def __init__(
        self,
        execute_single_task: Callable,
        max_parallel_tasks: int,
        resource_semaphore: asyncio.Semaphore,
    ) -> None:
        self._execute_single_task = execute_single_task
        self.max_parallel_tasks = max_parallel_tasks
        self.resource_semaphore = resource_semaphore

    @abstractmethod
    async def execute(self, plan: WorkflowPlan) -> Dict[str, Any]:
        """Execute workflow plan according to this strategy."""
        ...

    async def _safe_execute(self, task: AgentTask, ctx: Dict[str, Any]) -> dict:
        """Run _execute_single_task and convert any unhandled Exception to a failed result (#6459).

        CancelledError is re-raised so cooperative cancellation still works.
        """
        try:
            return await self._execute_single_task(task, ctx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Task %s raised during execution", task.task_id)
            return task.to_failed_result(repr(exc))

    async def _execute_if_due(
        self, task: AgentTask, needs: List[str], results: Dict[str, Any], ctx: Dict[str, Any]
    ) -> dict:
        """Run *task*, unless a task it needs did not complete: then the result says so (#24531)."""
        if dep := self._unmet(needs, results):
            return task.to_not_run_result(f"Not run: dependency {dep} did not complete")
        return await self._safe_execute(task, ctx)

    @staticmethod
    async def _cancel_and_collect(running: Iterable[asyncio.Task]) -> None:
        """Cancel what is still running and wait for it: a cancelled or failing run leaves no agent working."""
        left = list(running)
        for future in left:
            future.cancel()
        await asyncio.gather(*left, return_exceptions=True)

    @staticmethod
    def _unmet(needs: List[str], results: Dict[str, Any]) -> str | None:
        """The first of *needs* that did not complete; None when all did."""
        return next((dep for dep in needs if results.get(dep, {}).get("status") != "completed"), None)

    @staticmethod
    def _resolvable_needs(plan: WorkflowPlan) -> Dict[str, List[str]]:
        """What every task waits for, on its own list and in the plan's graph (#24531).

        Raises before any task runs when no order can satisfy that.

        Raises:
            WorkflowValidationError: a dependency outside the plan, or a cycle.
        """
        graph = plan.dependencies_graph
        needs = {t.task_id: list(dict.fromkeys([*t.dependencies, *graph.get(t.task_id, [])])) for t in plan.tasks}
        for task_id, deps in needs.items():
            if unknown := [dep for dep in deps if dep not in needs]:
                raise WorkflowValidationError(f"Task {task_id} depends on {unknown[0]}, which is not in the workflow")
        edges = [{"source": dep, "target": task_id} for task_id, deps in needs.items() for dep in deps]
        if cycle := WorkflowDAG([{"id": task_id} for task_id in needs], edges).detect_cycle():
            raise WorkflowValidationError(f"Task dependencies contain a cycle: {' -> '.join(cycle)}")
        return needs

    @staticmethod
    def _is_required_failure(task: AgentTask, result: dict) -> bool:
        """Check if task failure should stop the workflow."""
        return result.get("status") == "failed" and not task.metadata.get("optional", False)
