# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A workflow request's strategy is followed where the plan's dependencies allow it (#24522)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

import orchestrator as orchestrator_module
from api import orchestration
from api.schemas_workflows import WorkflowRequest
from autobot_shared.workflow import ExecutionStrategy
from orchestration.execution_strategies import ExecutionStrategyHandler
from orchestration.execution_strategies._requested import apply_requested_strategy
from orchestration.types import AgentTask, WorkflowDependencies, WorkflowPlan
from orchestration.workflow_planning import StrategyPlanner
from orchestration.workflow_runner import WorkflowRunner

_PLANNER = StrategyPlanner(agent_capabilities={})
_SIDE_BY_SIDE = {ExecutionStrategy.PARALLEL, ExecutionStrategy.PIPELINE, ExecutionStrategy.COLLABORATIVE}


class _Log:
    """Stands for the agents: the order in which tasks started and ended."""

    def __init__(self):
        self.events = []

    async def execute(self, task, _context):
        self.events.append(("start", task.task_id))
        for _ in range(5):
            await asyncio.sleep(0)
        self.events.append(("end", task.task_id))
        return {"status": "completed", "output": {}}

    def peak(self):
        running = peak = 0
        for kind, _task in self.events:
            running += 1 if kind == "start" else -1
            peak = max(peak, running)
        return peak


def _handler(log):
    deps = WorkflowDependencies(
        execute_single_task=log.execute,
        topological_sort_tasks=_PLANNER.topological_sort_tasks,
        dependencies_met=_PLANNER.dependencies_met,
        group_pipeline_stages=_PLANNER.group_pipeline_stages,
        enhance_task_for_collaboration=lambda task, _channel: task,
        coordinate_collaboration=AsyncMock(),
    )
    return ExecutionStrategyHandler(5, asyncio.Semaphore(5), deps)


def _task(task_id, needs=(), optional=False):
    task = AgentTask(task_id=task_id, agent_type="a", action="act", inputs={}, dependencies=list(needs))
    task.metadata["optional"] = optional
    return task


def _plan(tasks, planned, asked=None, graph=None):
    return WorkflowPlan(
        plan_id="p",
        goal="g",
        strategy=planned,
        tasks=tasks,
        dependencies_graph=graph or {},
        estimated_total_duration_seconds=1.0,
        resource_requirements={},
        success_criteria=[],
        metadata={"requested_strategy": asked.value} if asked else {},
    )


def _other(strategy):
    """A planner's choice that differs from *strategy*."""
    return ExecutionStrategy.PARALLEL if strategy == ExecutionStrategy.SEQUENTIAL else ExecutionStrategy.SEQUENTIAL


def _report(asked, used, reason=None, gives_up=None):
    report = {"asked": asked.value, "used": used.value, "reason": reason}
    return {**report, "gives_up": gives_up} if gives_up else report


@pytest.mark.parametrize("asked", list(ExecutionStrategy))
async def test_without_dependencies_every_strategy_is_followed(asked):
    log = _Log()
    plan = _plan([_task("a"), _task("b"), _task("c")], _other(asked), asked)

    await _handler(log).execute_by_strategy(plan)

    assert plan.strategy == asked
    given_up = None if asked == ExecutionStrategy.SEQUENTIAL else "planned_sequence"
    assert plan.metadata["strategy_request"] == _report(asked, asked, gives_up=given_up)
    assert log.peak() == (3 if asked in _SIDE_BY_SIDE else 1)


@pytest.mark.parametrize("asked", list(ExecutionStrategy))
async def test_with_dependencies_no_task_starts_before_what_it_needs_ended(asked):
    log = _Log()
    planned = _other(asked)
    plan = _plan([_task("late", needs=["early"]), _task("early")], planned, asked)

    results = await _handler(log).execute_by_strategy(plan)

    refused = asked == ExecutionStrategy.COLLABORATIVE
    used = planned if refused else asked
    reason = "collaborative_ignores_dependencies" if refused else None
    assert plan.metadata["strategy_request"] == _report(asked, used, reason)
    assert log.events.index(("end", "early")) < log.events.index(("start", "late"))
    assert len(results) == 2


@pytest.mark.parametrize(
    "asked, tasks, graph, reason",
    [
        (ExecutionStrategy.PIPELINE, [_task("a", needs=["gone"])], None, "dependencies_unresolvable"),
        (
            ExecutionStrategy.PARALLEL,
            [_task("a", needs=["b"]), _task("b", needs=["a"])],
            None,
            "dependencies_unresolvable",
        ),
        (ExecutionStrategy.PARALLEL, [_task("a"), _task("b")], {"b": ["a"]}, "dependencies_not_declared_on_tasks"),
        (
            ExecutionStrategy.PIPELINE,
            [_task("a", optional=True), _task("b", needs=["a"])],
            None,
            "pipeline_runs_dependents_of_a_failed_task",
        ),
    ],
    ids=["unknown-dependency", "cycle", "graph-only-dependency", "optional-prerequisite"],
)
def test_a_plan_that_would_run_out_of_order_keeps_the_planners_choice(asked, tasks, graph, reason):
    plan = _plan(tasks, ExecutionStrategy.SEQUENTIAL, asked, graph)

    apply_requested_strategy(plan, _PLANNER.topological_sort_tasks)

    assert plan.strategy == ExecutionStrategy.SEQUENTIAL
    assert plan.metadata["strategy_request"] == _report(asked, ExecutionStrategy.SEQUENTIAL, reason)


async def test_a_replan_with_dependencies_is_judged_again():
    first = _plan([_task("a"), _task("b")], ExecutionStrategy.SEQUENTIAL, ExecutionStrategy.COLLABORATIVE)
    handler = _handler(_Log())
    await handler.execute_by_strategy(first)
    replan = _plan([_task("a"), _task("b", needs=["a"])], first.strategy)
    replan.metadata = dict(first.metadata)

    await handler.execute_by_strategy(replan)

    assert replan.strategy == ExecutionStrategy.SEQUENTIAL
    assert replan.metadata["strategy_request"]["reason"] == "collaborative_ignores_dependencies"


async def test_a_fallback_plan_is_asked_for_the_same_strategy():
    runner = WorkflowRunner(MagicMock(), MagicMock(), {}, AsyncMock(), AsyncMock())
    runner.execute_workflow = AsyncMock(return_value={"success": True})
    plan = _plan([_task("a")], ExecutionStrategy.SEQUENTIAL, ExecutionStrategy.PARALLEL)
    plan.fallback_plans = [_plan([_task("b")], ExecutionStrategy.SEQUENTIAL)]

    await runner._attempt_failure_recovery(plan, RuntimeError("x"), {}, 0)

    assert runner.execute_workflow.await_args.args[0].metadata["requested_strategy"] == "parallel"


@pytest.mark.parametrize(
    "asked, planned, used",
    [
        (ExecutionStrategy.COLLABORATIVE, ExecutionStrategy.COLLABORATIVE, ExecutionStrategy.SEQUENTIAL),
        (ExecutionStrategy.PIPELINE, ExecutionStrategy.COLLABORATIVE, ExecutionStrategy.SEQUENTIAL),
        (ExecutionStrategy.COLLABORATIVE, ExecutionStrategy.PARALLEL, ExecutionStrategy.PARALLEL),
    ],
    ids=["asked-is-the-unsafe-planned", "both-unsafe", "planned-is-safe"],
)
def test_a_refusal_never_falls_back_to_a_strategy_that_is_unsafe_itself(asked, planned, used):
    optional = asked == ExecutionStrategy.PIPELINE
    plan = _plan([_task("a", optional=optional), _task("b", needs=["a"])], planned, asked)

    apply_requested_strategy(plan, _PLANNER.topological_sort_tasks)

    assert plan.strategy == used
    assert plan.metadata["strategy_request"]["reason"] is not None


@pytest.mark.parametrize("asked", [ExecutionStrategy.PARALLEL, ExecutionStrategy.SEQUENTIAL])
def test_dependencies_that_were_not_understood_run_one_at_a_time(asked):
    plan = _plan([_task("a"), _task("b")], ExecutionStrategy.PARALLEL, asked)
    plan.metadata["unreadable_dependencies"] = ["task 2: 'x'"]

    apply_requested_strategy(plan, _PLANNER.topological_sort_tasks)

    reason = None if asked == ExecutionStrategy.SEQUENTIAL else "dependencies_not_understood"
    assert plan.strategy == ExecutionStrategy.SEQUENTIAL
    assert plan.metadata["strategy_request"] == _report(asked, ExecutionStrategy.SEQUENTIAL, reason)


async def test_a_lower_limit_does_not_judge_the_strategy_twice(monkeypatch):
    judged = MagicMock()
    monkeypatch.setattr("orchestration.execution_strategies.apply_requested_strategy", judged)
    plan = _plan([_task("a"), _task("b")], ExecutionStrategy.PARALLEL)
    plan.metadata["max_parallel_tasks"] = 1
    log = _Log()

    await _handler(log).execute_by_strategy(plan)

    assert judged.call_count == 1 and log.peak() == 1


async def test_the_built_in_fallback_plan_keeps_its_order_when_asked_to_run_side_by_side():
    planner = StrategyPlanner(agent_capabilities={})
    planner._bind_skill_to_task = AsyncMock()
    plan = await planner.build_workflow_plan("g", planner.create_fallback_plan("g"))
    plan.metadata["requested_strategy"] = "parallel"
    log = _Log()

    await _handler(log).execute_by_strategy(plan)

    assert log.peak() == 1 and plan.tasks[1].dependencies == [plan.tasks[0].task_id]


async def test_a_run_without_a_requested_strategy_is_the_planners():
    plan = _plan([_task("a"), _task("b")], ExecutionStrategy.PARALLEL)
    log = _Log()

    await _handler(log).execute_by_strategy(plan)

    assert plan.strategy == ExecutionStrategy.PARALLEL and log.peak() == 2
    assert "strategy_request" not in plan.metadata


@pytest.mark.parametrize("asked", [None, "parallel"])
async def test_the_result_says_what_became_of_a_named_strategy(monkeypatch, asked):
    plan = _plan([_task("a")], ExecutionStrategy.SEQUENTIAL)
    handler = _handler(_Log())

    async def run(ran):
        return {"plan_id": ran.plan_id, "results": await handler.execute_by_strategy(ran)}

    conductor = SimpleNamespace(create_workflow_plan=AsyncMock(return_value=plan), execute_workflow=run)
    monkeypatch.setattr(orchestrator_module, "get_orchestrator_sync", lambda: conductor)

    result = await orchestrator_module.create_and_execute_workflow("g", strategy=asked)

    expected = _report(ExecutionStrategy.PARALLEL, ExecutionStrategy.PARALLEL) if asked else None
    assert result.get("strategy_request") == expected


def _client():
    app = FastAPI()
    app.include_router(orchestration.router)
    app.dependency_overrides[orchestration.get_current_user] = lambda: {"user_id": "alice"}
    return TestClient(app)


def test_an_unknown_strategy_is_a_422_that_names_the_known_ones():
    answer = _client().post("/workflow/execute", json={"goal": "list files", "strategy": "zigzag"})

    assert answer.status_code == 422
    assert all(strategy.value in answer.text for strategy in ExecutionStrategy)


def test_the_request_model_takes_the_enums_values_and_none():
    assert WorkflowRequest(goal="g").strategy is None
    assert WorkflowRequest(goal="g", strategy="pipeline").strategy == "pipeline"
    with pytest.raises(ValidationError):
        WorkflowRequest(goal="g", strategy="")
