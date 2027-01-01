# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Collaborative execution strategy (GH #6830).

Moved from enhanced_orchestration.execution_strategies._collaborative to
orchestration.execution_strategies._collaborative (issue #10666 B3).
"""

import asyncio
from typing import Any, Callable, Dict, List

from autobot_shared.logging_manager import get_logger

from ..types import WorkflowPlan
from ._base import BaseExecutionStrategy

logger = get_logger(__name__)


class CollaborativeStrategy(BaseExecutionStrategy):
    """Execute tasks collaboratively with inter-agent communication."""

    coordination_prefix = "autobot:orchestrator:coord:"

    def __init__(
        self,
        execute_single_task: Callable,
        max_parallel_tasks: int,
        resource_semaphore: asyncio.Semaphore,
        enhance_task_for_collaboration: Callable,
        coordinate_collaboration: Callable,
    ) -> None:
        super().__init__(execute_single_task, max_parallel_tasks, resource_semaphore)
        self._enhance_task_for_collaboration = enhance_task_for_collaboration
        self._coordinate_collaboration = coordinate_collaboration

    async def execute(self, plan: WorkflowPlan) -> Dict[str, Any]:
        """Execute tasks collaboratively, each once the tasks it depends on have completed (#24531)."""
        needs = self._resolvable_needs(plan)  # refused before anything starts
        results: Dict[str, Any] = {}

        # Create collaboration channels
        collab_channel = f"{self.coordination_prefix}collab:{plan.plan_id}"

        # Start collaboration coordinator
        coordinator_task = asyncio.create_task(self._coordinate_collaboration(collab_channel))
        try:
            await self._run_as_dependencies_end(plan, needs, collab_channel, results)
        finally:
            # Stop coordinator and wait for its cleanup (finally/unsubscribe) to complete (#6431)
            coordinator_task.cancel()
            try:
                await coordinator_task
            except asyncio.CancelledError:
                pass

        return results

    async def _run_as_dependencies_end(
        self, plan: WorkflowPlan, needs: Dict[str, List[str]], channel: str, results: Dict[str, Any]
    ) -> None:
        """Start every task whose dependencies have a result; those that are ready together run together."""
        pending = list(plan.tasks)
        running: Dict[asyncio.Task, str] = {}
        try:
            while pending or running:
                for task in [t for t in pending if all(dep in results for dep in needs[t.task_id])]:
                    pending.remove(task)
                    enhanced_task = self._enhance_task_for_collaboration(task, channel)
                    run = self._execute_if_due(enhanced_task, needs[task.task_id], results, results)
                    running[asyncio.create_task(run)] = task.task_id
                done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for future in done:
                    results[running.pop(future)] = await future
        finally:
            await self._cancel_and_collect(running)
