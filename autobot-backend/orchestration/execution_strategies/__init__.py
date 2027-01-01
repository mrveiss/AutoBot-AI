# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Execution strategies package (GH #6830 refactor).

Decomposed from single 317-LOC god class into per-strategy files:
- _base: BaseExecutionStrategy ABC + shared helpers
- _sequential: SequentialStrategy
- _parallel: ParallelStrategy
- _pipeline: PipelineStrategy
- _collaborative: CollaborativeStrategy
- _adaptive: AdaptiveStrategy

ExecutionStrategyHandler is the thin dispatcher that selects and instantiates
the appropriate strategy based on the workflow plan.

Moved from enhanced_orchestration.execution_strategies to
orchestration.execution_strategies (issue #10666 B3).
"""

import asyncio
from dataclasses import replace
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from autobot_shared.workflow import ExecutionStrategy

from ..types import WorkflowDependencies, WorkflowPlan
from ._adaptive import AdaptiveStrategy
from ._collaborative import CollaborativeStrategy
from ._parallel import ParallelStrategy
from ._pipeline import PipelineStrategy
from ._requested import StrategyRequestJudge, apply_requested_strategy, with_strategy_report
from ._sequential import SequentialStrategy

logger = get_logger(__name__)


class ExecutionStrategyHandler:
    """Thin dispatcher for execution strategies (GH #6830 refactor).

    Selects and instantiates the appropriate strategy based on the workflow
    plan's strategy field. All dependencies are injected at construction.
    """

    def __init__(
        self,
        max_parallel_tasks: int,
        resource_semaphore: asyncio.Semaphore,
        deps: WorkflowDependencies,
    ) -> None:
        """Initialize with shared deps; lazily construct strategy instances."""
        self.max_parallel_tasks = max_parallel_tasks
        self.resource_semaphore = resource_semaphore
        self._deps = deps
        shared_args = (deps.execute_single_task, max_parallel_tasks, resource_semaphore)

        # Construct per-strategy instances with their specific dependencies
        seq = SequentialStrategy(*shared_args, deps.topological_sort_tasks, deps.dependencies_met)
        par = ParallelStrategy(*shared_args, deps.dependencies_met)
        pip = PipelineStrategy(*shared_args, deps.group_pipeline_stages)
        col = CollaborativeStrategy(*shared_args, deps.enhance_task_for_collaboration, deps.coordinate_collaboration)
        adp = AdaptiveStrategy(seq, par)

        self._strategies = {
            ExecutionStrategy.SEQUENTIAL: seq,
            ExecutionStrategy.PARALLEL: par,
            ExecutionStrategy.PIPELINE: pip,
            ExecutionStrategy.COLLABORATIVE: col,
            ExecutionStrategy.ADAPTIVE: adp,
        }

    async def execute_by_strategy(self, plan: WorkflowPlan) -> Dict[str, Any]:
        """Execute workflow based on its strategy (Issue #315: extracted).

        ``plan.metadata["max_parallel_tasks"]`` lowers the limit for this run only
        (#24510); it can never raise it above this handler's own.
        ``plan.metadata["requested_strategy"]`` replaces the planner's strategy
        where the plan's dependencies allow it (#24522).
        """
        apply_requested_strategy(plan, self._deps.topological_sort_tasks)
        limit = plan.metadata.get("max_parallel_tasks")
        if limit and limit < self.max_parallel_tasks:
            return await self._for_one_run(limit)._run_strategy(plan)
        return await self._run_strategy(plan)

    async def _run_strategy(self, plan: WorkflowPlan) -> Dict[str, Any]:
        handler = self._strategies.get(plan.strategy, self._strategies[ExecutionStrategy.ADAPTIVE])
        return await handler.execute(plan)

    def _for_one_run(self, limit: int) -> "ExecutionStrategyHandler":
        """A handler holding one run to *limit* tasks, inside the shared semaphore (#24510).

        The run's slot is taken before the shared one, never the other way round,
        so runs cannot deadlock each other. Every strategy goes through it, those
        that gather their tasks without counting included.
        """
        run_slots = asyncio.Semaphore(limit)
        execute = self._deps.execute_single_task

        async def in_a_run_slot(task, context):
            async with run_slots:
                return await execute(task, context)

        return ExecutionStrategyHandler(
            limit, self.resource_semaphore, replace(self._deps, execute_single_task=in_a_run_slot)
        )


__all__ = ["ExecutionStrategyHandler", "StrategyRequestJudge", "with_strategy_report"]
