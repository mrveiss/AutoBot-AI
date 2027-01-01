# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A workflow request's parallel-task limit holds for its own run and no other (#24510)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

import orchestrator as orchestrator_module
from api import orchestration
from api.schemas_workflows import WorkflowRequest
from autobot_shared.workflow import ExecutionStrategy
from orchestration.execution_strategies import ExecutionStrategyHandler, _parallel
from orchestration.subagent_dispatcher import SubagentDispatcher
from orchestration.types import AgentTask, WorkflowDependencies, WorkflowPlan
from orchestration.workflow_planning import StrategyPlanner
from orchestration.workflow_runner import WorkflowRunner

_CONFIGURED = 3
_COUNTING_STRATEGIES = [ExecutionStrategy.PARALLEL, ExecutionStrategy.PIPELINE, ExecutionStrategy.COLLABORATIVE]


class _Peaks:
    """Stands for the agents: how many tasks ran at once, per run and over all."""

    def __init__(self):
        self.running, self.peak, self.done = {}, {}, []
        self.shared = asyncio.Semaphore(_CONFIGURED)

    async def execute(self, task, _context):
        async with self.shared:  # as _execute_single_agent_task does
            return await self._count(task)

    async def _count(self, task):
        run = task.task_id.split("-")[0]
        for key in (run, "all"):
            self.running[key] = self.running.get(key, 0) + 1
            self.peak[key] = max(self.peak.get(key, 0), self.running[key])
        for _ in range(5):
            await asyncio.sleep(0)
        for key in (run, "all"):
            self.running[key] -= 1
        self.done.append(task.task_id)
        return {"status": "completed", "output": {}}


def _met(task, results):
    return all(dep in results for dep in task.dependencies)


def _handler(peaks, configured=_CONFIGURED):
    deps = WorkflowDependencies(
        execute_single_task=peaks.execute,
        topological_sort_tasks=lambda tasks, _graph: tasks,
        dependencies_met=_met,
        group_pipeline_stages=lambda tasks, _graph: [tasks],
        enhance_task_for_collaboration=lambda task, _channel: task,
        coordinate_collaboration=AsyncMock(),
    )
    peaks.shared = asyncio.Semaphore(configured)
    return ExecutionStrategyHandler(configured, peaks.shared, deps)


def _plan(run, strategy=ExecutionStrategy.PARALLEL, limit=None, count=5, deps=None):
    tasks = [
        AgentTask(task_id=f"{run}-{n}", agent_type="a", action="act", inputs={}, dependencies=(deps or {}).get(n, []))
        for n in range(count)
    ]
    return WorkflowPlan(
        plan_id=run,
        goal="g",
        strategy=strategy,
        tasks=tasks,
        dependencies_graph={},
        estimated_total_duration_seconds=1.0,
        resource_requirements={},
        success_criteria=[],
        metadata={"max_parallel_tasks": limit},
    )


@pytest.mark.parametrize("strategy", _COUNTING_STRATEGIES)
async def test_a_runs_limit_holds_and_every_task_still_runs(strategy):
    peaks = _Peaks()

    results = await _handler(peaks).execute_by_strategy(_plan("r", strategy, limit=2))

    assert peaks.peak["r"] == 2
    assert len(results) == 5 and len(peaks.done) == 5


@pytest.mark.parametrize("first, second", [(1, 2), (2, 2)], ids=["different", "more-than-the-shared"])
@pytest.mark.parametrize("strategy", _COUNTING_STRATEGIES)
async def test_two_runs_at_once_keep_their_own_limits_inside_the_shared_one(strategy, first, second):
    peaks = _Peaks()
    handler = _handler(peaks)

    await asyncio.gather(
        handler.execute_by_strategy(_plan("one", strategy, limit=first)),
        handler.execute_by_strategy(_plan("two", strategy, limit=second)),
    )

    assert peaks.peak["one"] <= first and peaks.peak["two"] <= second
    assert max(peaks.peak["one"], peaks.peak["two"]) == second
    assert peaks.peak["all"] == _CONFIGURED and len(peaks.done) == 10
    assert handler.max_parallel_tasks == _CONFIGURED


@pytest.mark.parametrize("limit", [None, 50], ids=["none-given", "above-the-configured"])
async def test_without_a_lower_limit_the_configured_one_holds(limit):
    peaks = _Peaks()

    results = await _handler(peaks).execute_by_strategy(_plan("r", limit=limit))

    assert peaks.peak["r"] == _CONFIGURED
    assert len(results) == 5


async def test_an_adaptive_batch_looks_past_tasks_that_wait_for_a_later_one():
    peaks = _Peaks()
    plan = _plan("r", count=2, deps={0: ["r-1"]})
    adaptive = _handler(peaks, configured=1)._strategies[ExecutionStrategy.ADAPTIVE]

    results = await adaptive.execute(plan)

    assert peaks.done == ["r-1", "r-0"]
    assert {result["status"] for result in results.values()} == {"completed"}


async def test_the_reflection_dispatcher_does_not_keep_an_earlier_runs_limit(monkeypatch):
    shared = SubagentDispatcher(max_parallel=10)
    shared._reflection_pass = AsyncMock(side_effect=lambda _task, result: result)
    monkeypatch.setattr(_parallel, "SUBAGENT_REFLECTION_ENABLED", True)
    monkeypatch.setattr("orchestration.subagent_dispatcher._orchestrator_instance", shared)
    peaks = _Peaks()
    handler = _handler(peaks)

    await handler.execute_by_strategy(_plan("one", limit=1))
    await handler.execute_by_strategy(_plan("two"))

    assert (peaks.peak["one"], peaks.peak["two"]) == (1, _CONFIGURED)
    assert shared.max_parallel == 10 and len(peaks.done) == 10


async def test_a_revised_text_or_a_timeout_in_a_batch_is_still_a_result(monkeypatch):
    async def reflect(subtask, result):
        if subtask.task_id == "r-1":
            raise asyncio.TimeoutError
        return "revised" if subtask.task_id == "r-0" else result

    shared = SubagentDispatcher()
    shared._reflection_pass = reflect
    monkeypatch.setattr(_parallel, "SUBAGENT_REFLECTION_ENABLED", True)
    monkeypatch.setattr("orchestration.subagent_dispatcher._orchestrator_instance", shared)
    peaks = _Peaks()
    strategy = _handler(peaks)._strategies[ExecutionStrategy.PARALLEL]
    strategy._dependencies_met = StrategyPlanner.dependencies_met.__get__(object())

    results = await strategy.execute(_plan("r", count=4, deps={2: ["r-0"], 3: ["r-1"]}))

    assert (results["r-0"]["status"], results["r-0"]["output"]) == ("completed", "revised")
    assert results["r-1"]["status"] == "failed" and "TimeoutError" in results["r-1"]["error"]
    assert (results["r-2"]["status"], results["r-3"]["status"]) == ("completed", "failed")


async def test_a_fallback_plan_runs_under_the_limit_of_the_run():
    runner = WorkflowRunner(MagicMock(), MagicMock(), {}, AsyncMock(), AsyncMock(), max_parallel_tasks=_CONFIGURED)
    runner.execute_workflow = AsyncMock(return_value={"success": True})
    plan = _plan("r", limit=1)
    plan.fallback_plans = [_plan("fallback")]

    await runner._attempt_failure_recovery(plan, RuntimeError("x"), {}, 0)

    assert runner.execute_workflow.await_args.args[0].metadata["max_parallel_tasks"] == 1


async def test_the_limit_travels_on_the_plan_it_was_asked_for(monkeypatch):
    plan = _plan("r")
    conductor = SimpleNamespace(create_workflow_plan=AsyncMock(return_value=plan), execute_workflow=AsyncMock())
    monkeypatch.setattr(orchestrator_module, "get_orchestrator_sync", lambda: conductor)

    await orchestrator_module.create_and_execute_workflow("g", None, 2)

    assert conductor.execute_workflow.await_args.args[0].metadata["max_parallel_tasks"] == 2


def _route_world(monkeypatch):
    conductor = SimpleNamespace(
        config=SimpleNamespace(max_parallel_tasks=_CONFIGURED),
        agent_capabilities={},
        get_performance_report=lambda: {},
    )
    run = AsyncMock(side_effect=lambda *_args: {"plan_id": "p", "results": {}})
    monkeypatch.setattr(orchestration, "_ORCHESTRATOR_AVAILABLE", True)
    monkeypatch.setattr(orchestration, "orchestrator", conductor)
    monkeypatch.setattr(orchestration, "create_and_execute_workflow", run)
    monkeypatch.setattr(orchestration, "admit_goal", lambda *_args: None)
    monkeypatch.setattr(orchestration, "_classification_status", dict)
    return run


@pytest.mark.parametrize("asked, used", [(1, 1), (None, _CONFIGURED), (50, _CONFIGURED)])
async def test_a_request_names_the_limit_used_and_leaves_the_status_alone(monkeypatch, asked, used):
    run = _route_world(monkeypatch)
    request = WorkflowRequest(goal="list files", strategy="parallel", max_parallel_tasks=asked)

    answer = await orchestration.execute_workflow(request, MagicMock(), {"user_id": "alice"})
    status = await orchestration.get_orchestration_status(True)

    assert run.await_args.args[2:] == (asked, "parallel")
    assert json.loads(answer.body)["details"]["max_parallel_tasks"] == used
    assert json.loads(status.body)["max_parallel_tasks"] == _CONFIGURED


def test_a_request_has_no_limit_of_its_own_unless_it_names_one():
    assert WorkflowRequest(goal="g").max_parallel_tasks is None
    with pytest.raises(ValidationError):
        WorkflowRequest(goal="g", max_parallel_tasks=0)
