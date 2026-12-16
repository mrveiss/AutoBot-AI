# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for StrategyPlanner.topological_sort_tasks and its sequential consumer (#23252).

These use the real sort, never an identity stub, so an inverted order or a silent
cycle append fails here.
"""

import asyncio

import pytest

from autobot_shared.workflow import ExecutionStrategy
from exceptions import WorkflowValidationError
from orchestration.execution_strategies import ExecutionStrategyHandler
from orchestration.types import AgentTask, WorkflowDependencies, WorkflowPlan
from orchestration.workflow_planning import StrategyPlanner

_PLANNER = StrategyPlanner(agent_capabilities={})


def _task(task_id: str, deps: list = None, priority: int = 5) -> AgentTask:
    return AgentTask(
        task_id=task_id,
        agent_type="test_agent",
        action="test",
        inputs={},
        dependencies=deps or [],
        priority=priority,
    )


def _graph(tasks) -> dict:
    return {t.task_id: t.dependencies for t in tasks}


def _ids(tasks, graph=None) -> list:
    return [t.task_id for t in _PLANNER.topological_sort_tasks(tasks, graph if graph is not None else _graph(tasks))]


def test_dependency_comes_before_dependent():
    assert _ids([_task("B", ["A"]), _task("A")]) == ["A", "B"]


def test_a_declared_dependency_missing_from_the_graph_is_still_ordered_first():
    """The run waits on ``task.dependencies``, so the sort honours them even when the plan graph omits the edge."""
    assert _ids([_task("B", ["A"]), _task("A")], graph={}) == ["A", "B"]


def test_chain_given_in_reverse_is_ordered():
    tasks = [_task("D", ["C"]), _task("C", ["B"]), _task("B", ["A"]), _task("A")]
    assert _ids(tasks) == ["A", "B", "C", "D"]


def test_diamond_respects_all_edges():
    tasks = [_task("D", ["B", "C"]), _task("B", ["A"]), _task("C", ["A"]), _task("A")]
    assert _ids(tasks) == ["A", "B", "C", "D"]


def test_ties_keep_input_order():
    assert _ids([_task("z"), _task("m"), _task("a")]) == ["z", "m", "a"]


def test_higher_priority_goes_first_among_ready_tasks():
    assert _ids([_task("low", priority=1), _task("high", priority=9)]) == ["high", "low"]


def test_unknown_dependency_is_ignored_by_the_sort():
    assert _ids([_task("B", ["ghost"]), _task("A")]) == ["B", "A"]


@pytest.mark.parametrize(
    "tasks",
    [
        [_task("A", ["B"]), _task("B", ["A"])],
        [_task("A", ["A"])],
        [_task("ok"), _task("X", ["Z"]), _task("Y", ["X"]), _task("Z", ["Y"])],
    ],
)
def test_cycle_raises_and_is_never_appended(tasks):
    with pytest.raises(WorkflowValidationError, match="cycle"):
        _PLANNER.topological_sort_tasks(tasks, _graph(tasks))


def test_a_cycle_only_in_the_declared_dependencies_still_raises():
    """The plan graph is empty, but the tasks declare A -> B -> A: the merged edges are cycle-checked too."""
    with pytest.raises(WorkflowValidationError, match="cycle"):
        _PLANNER.topological_sort_tasks([_task("A", ["B"]), _task("B", ["A"])], {})


def _handler() -> ExecutionStrategyHandler:
    async def _execute(task, ctx):
        return {"status": "completed", "output": {}, "execution_time": 0.0, "agent": "test_agent"}

    async def _noop(channel):
        pass

    deps = WorkflowDependencies(
        execute_single_task=_execute,
        topological_sort_tasks=_PLANNER.topological_sort_tasks,
        dependencies_met=_PLANNER.dependencies_met,
        group_pipeline_stages=lambda tasks, graph: [tasks],
        enhance_task_for_collaboration=lambda task, channel: task,
        coordinate_collaboration=_noop,
    )
    return ExecutionStrategyHandler(max_parallel_tasks=5, resource_semaphore=asyncio.Semaphore(5), deps=deps)


def _plan(tasks) -> WorkflowPlan:
    return WorkflowPlan(
        plan_id="plan-1",
        goal="test",
        strategy=ExecutionStrategy.SEQUENTIAL,
        tasks=tasks,
        dependencies_graph=_graph(tasks),
        estimated_total_duration_seconds=1.0,
        resource_requirements={},
        success_criteria=[],
    )


@pytest.mark.asyncio
async def test_sequential_completes_a_chain_given_in_reverse_input_order():
    tasks = [_task("C", ["B"]), _task("B", ["A"]), _task("A")]
    strategy = _handler()._strategies[ExecutionStrategy.SEQUENTIAL]
    results = await asyncio.wait_for(strategy.execute(_plan(tasks)), timeout=5)
    assert [results[t]["status"] for t in ("A", "B", "C")] == ["completed"] * 3
    assert list(results) == ["A", "B", "C"]


@pytest.mark.asyncio
async def test_wait_for_dependencies_raises_on_unscheduled_dependency():
    strategy = _handler()._strategies[ExecutionStrategy.SEQUENTIAL]
    with pytest.raises(WorkflowValidationError, match="not scheduled"):
        await asyncio.wait_for(strategy._wait_for_dependencies(_task("B", ["A"]), {}), timeout=5)


@pytest.mark.asyncio
async def test_wait_for_dependencies_raises_on_dependency_outside_the_workflow():
    strategy = _handler()._strategies[ExecutionStrategy.SEQUENTIAL]
    with pytest.raises(WorkflowValidationError, match="not in the workflow"):
        await asyncio.wait_for(strategy._wait_for_dependencies(_task("B", ["ghost"]), {}), timeout=5)


@pytest.mark.asyncio
async def test_a_plan_with_an_unknown_dependency_is_refused_before_any_task_runs():
    """A completed task's result is never lost to a later refusal: the check runs before the first task (#23262)."""
    strategy = _handler()._strategies[ExecutionStrategy.SEQUENTIAL]
    ran = []

    async def _record(task, ctx):
        ran.append(task.task_id)
        return {"status": "completed", "output": {}, "execution_time": 0.0, "agent": "test_agent"}

    strategy._execute_single_task = _record
    with pytest.raises(WorkflowValidationError, match="not in the workflow"):
        await asyncio.wait_for(strategy.execute(_plan([_task("A"), _task("B", ["ghost"])])), timeout=5)
    assert ran == []
