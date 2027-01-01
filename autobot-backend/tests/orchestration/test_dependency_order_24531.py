# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The collaborative and pipeline strategies start a task only after what it depends on (#24531)."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from autobot_shared.workflow import ExecutionStrategy
from exceptions import WorkflowValidationError
from orchestration.execution_strategies import ExecutionStrategyHandler
from orchestration.types import AgentTask, WorkflowDependencies, WorkflowPlan
from orchestration.workflow_planning import StrategyPlanner

_PLANNER = StrategyPlanner(agent_capabilities={})
_BOTH = [ExecutionStrategy.COLLABORATIVE, ExecutionStrategy.PIPELINE]
_DIAMOND = {"a": [], "b": ["a"], "c": ["a"], "d": ["b", "c"]}


async def _run(strategy, needs, failing=(), graph_only=False):
    events = []

    async def execute(task, _context):
        events.append(("start", task.task_id))
        for _ in range(5):
            await asyncio.sleep(0)
        events.append(("end", task.task_id))
        return {"status": "failed" if task.task_id in failing else "completed", "output": {}}

    deps = WorkflowDependencies(
        execute_single_task=execute,
        topological_sort_tasks=_PLANNER.topological_sort_tasks,
        dependencies_met=_PLANNER.dependencies_met,
        group_pipeline_stages=_PLANNER.group_pipeline_stages,
        enhance_task_for_collaboration=lambda task, _channel: task,
        coordinate_collaboration=AsyncMock(),
    )
    tasks = [
        AgentTask(
            task_id=name, agent_type="a", action="act", inputs={}, dependencies=[] if graph_only else list(wanted)
        )
        for name, wanted in needs.items()
    ]
    plan = WorkflowPlan(
        plan_id="p",
        goal="g",
        strategy=strategy,
        tasks=tasks,
        dependencies_graph=dict(needs) if graph_only else {},
        estimated_total_duration_seconds=1.0,
        resource_requirements={},
        success_criteria=[],
    )
    handler = ExecutionStrategyHandler(5, asyncio.Semaphore(5), deps)
    try:
        return events, await handler.execute_by_strategy(plan)
    except WorkflowValidationError as exc:
        return events, exc


@pytest.mark.parametrize("strategy", _BOTH)
@pytest.mark.parametrize(
    "needs, graph_only",
    [({"c": ["b"], "b": ["a"], "a": []}, False), (_DIAMOND, False), (_DIAMOND, True)],
    ids=["chain", "diamond", "diamond-in-the-graph"],
)
async def test_a_task_starts_after_everything_it_depends_on(strategy, needs, graph_only):
    events, results = await _run(strategy, needs, graph_only=graph_only)

    assert set(results) == set(needs)
    for task, wanted in needs.items():
        assert all(events.index(("end", dep)) < events.index(("start", task)) for dep in wanted)


@pytest.mark.parametrize("strategy", _BOTH)
async def test_tasks_without_open_dependencies_still_run_together(strategy):
    events, _ = await _run(strategy, _DIAMOND)

    assert events.index(("start", "c")) < events.index(("end", "b"))


@pytest.mark.parametrize("strategy", _BOTH)
async def test_a_dependent_of_a_failed_task_is_not_run_and_the_result_says_so(strategy):
    events, results = await _run(strategy, {"a": [], "b": ["a"]}, failing={"a"})

    assert ("start", "b") not in events
    assert results["b"]["error"] == "Not run: dependency a did not complete"


@pytest.mark.parametrize("strategy", _BOTH)
@pytest.mark.parametrize(
    "needs", [{"x": [], "a": ["b"], "b": ["a"]}, {"x": [], "a": ["gone"]}], ids=["cycle", "unknown"]
)
async def test_a_dependency_that_cannot_be_resolved_fails_before_anything_runs(strategy, needs):
    events, outcome = await _run(strategy, needs)

    assert isinstance(outcome, WorkflowValidationError) and events == []


def test_the_stages_are_never_completed_by_lumping_the_rest_together():
    tasks = [AgentTask(task_id="a", agent_type="a", action="act", inputs={}, dependencies=["gone"])]

    with pytest.raises(WorkflowValidationError):
        _PLANNER.group_pipeline_stages(tasks, {})
