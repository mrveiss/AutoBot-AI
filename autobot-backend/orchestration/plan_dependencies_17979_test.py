# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A dependency the planner states reaches the plan, the steps and the order they run in (#17979)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents.llm_failsafe_agent import LLMTier
from autobot_shared.workflow import ExecutionStrategy
from orchestration.execution_strategies import ExecutionStrategyHandler
from orchestration.orchestrator_prompts import build_planning_prompt
from orchestration.plan_dependencies import UNREADABLE_DEPENDENCIES, carried_dependencies, map_plan_dependencies
from orchestration.types import WorkflowDependencies
from orchestration.workflow_planning import StrategyPlanner

_IDS = ["g0", "g1", "g2"]


def _spec(deps=None, ident=None, agent="system", action="act"):
    spec = {"agent": agent, "action": action, "dependencies": deps or []}
    return spec if ident is None else {**spec, "id": ident}


def _graph(*specs):
    graph, unreadable, _ = map_plan_dependencies(list(specs), _IDS[: len(specs)])
    return [graph[task] for task in _IDS[: len(specs)]], unreadable


@pytest.mark.parametrize(
    "specs, expected",
    [
        ([_spec(ident="t1"), _spec(["t1"], ident="t2")], [[], ["g0"]]),
        ([_spec(ident=1), _spec(["1"], ident=2)], [[], ["g0"]]),
        ([_spec(action="fetch"), _spec(["fetch"], action="sum")], [[], ["g0"]]),
        ([_spec(agent="scout"), _spec("scout", agent="writer")], [[], ["g0"]]),
        ([_spec(), _spec(["task_1"])], [[], ["g0"]]),
        ([_spec(), _spec(["task_0"])], [[], ["g0"]]),
        ([_spec(), _spec(["1"]), _spec(["2"])], [[], ["g0"], ["g1"]]),
        ([_spec(), _spec()], [[], []]),
    ],
    ids=["id", "number-id", "action", "agent", "from-one", "from-zero", "chain", "none"],
)
def test_a_reference_that_can_mean_one_task_is_read(specs, expected):
    assert _graph(*specs) == (expected, [])


@pytest.mark.parametrize(
    "specs",
    [
        [_spec(ident="t1"), _spec(["t9"], ident="t2")],
        [_spec(ident="t1"), _spec(ident="t1"), _spec(["t1"])],
        [_spec(ident="t1"), _spec(["t2"], ident="t2")],
        [_spec(), _spec(), _spec(["1"])],
        [_spec(), _spec(), _spec(["act"])],
        [_spec(), _spec([{"task": 1}])],
        [_spec(["t2"], ident="t1"), _spec(["t1"], ident="t2")],
        [_spec(), _spec(["-1"])],
    ],
    ids=["undefined", "doubled-id", "itself", "either-base", "shared-name", "not-text", "cycle", "minus"],
)
def test_a_reference_that_cannot_be_read_is_kept_as_not_understood(specs):
    graph, unreadable = _graph(*specs)

    assert not any(graph) and unreadable


def test_a_cycle_costs_only_its_own_edges_and_names_its_tasks():
    specs = [_spec(["t2"], ident="t1"), _spec(["t1"], ident="t2"), _spec(["t1"], ident="t3")]

    graph, unreadable = _graph(*specs)

    assert graph == [[], [], ["g0"]]
    assert unreadable == ["tasks 1, 2 wait for each other in a cycle"]


def test_a_dependency_on_a_task_that_will_not_run_passes_to_its_own():
    tasks = [
        SimpleNamespace(task_id=name, dependencies=deps)
        for name, deps in [("a", []), ("b", ["a"]), ("c", ["b"]), ("d", ["c", "gone"])]
    ]

    needs = carried_dependencies(tasks, {"a", "d"})

    assert (needs["d"], needs["a"]) == (["a", "gone"], [])


def test_the_example_in_the_prompt_shows_a_dependency():
    assert '"dependencies": ["t1"]' in build_planning_prompt("g", "{}")


def test_the_prompt_gives_the_model_an_id_to_name():
    prompt = build_planning_prompt("g", "{}")

    assert '"id": "t1"' in prompt and '"dependencies": ["task_ids"]' not in prompt


async def _plan(tasks, strategy="parallel"):
    planner = StrategyPlanner(agent_capabilities={})
    planner._bind_skill_to_task = AsyncMock()
    return planner, await planner.build_workflow_plan("g", {"strategy": strategy, "tasks": tasks})


async def _run(planner, plan):
    events = []

    async def execute(task, _context):
        events.append(("start", task.action))
        await asyncio.sleep(0)
        events.append(("end", task.action))
        return {"status": "completed", "output": {}}

    deps = WorkflowDependencies(
        execute, planner.topological_sort_tasks, planner.dependencies_met, planner.group_pipeline_stages, None, None
    )
    await ExecutionStrategyHandler(5, asyncio.Semaphore(5), deps).execute_by_strategy(plan)
    return events


_DEPENDENT_FIRST = [
    {"id": "t2", "action": "second", "dependencies": ["t1"], "priority": 9},
    {"id": "t1", "action": "first", "dependencies": []},
]


async def test_two_dependent_tasks_run_in_the_order_the_model_gave():
    planner, plan = await _plan(_DEPENDENT_FIRST)

    events = await _run(planner, plan)

    dependent, prerequisite = plan.tasks
    assert dependent.dependencies == [prerequisite.task_id] == plan.dependencies_graph[dependent.task_id]
    assert events.index(("end", "first")) < events.index(("start", "second"))
    assert UNREADABLE_DEPENDENCIES not in plan.metadata


async def test_a_plan_with_an_unread_dependency_runs_one_at_a_time_as_listed():
    tasks = [{"action": "a", "priority": 1}, {"action": "b", "dependencies": ["the thing"], "priority": 9}]
    planner, plan = await _plan(tasks)

    events = await _run(planner, plan)

    assert events == [("start", "a"), ("end", "a"), ("start", "b"), ("end", "b")]
    assert plan.strategy == ExecutionStrategy.SEQUENTIAL and plan.metadata[UNREADABLE_DEPENDENCIES]


def test_the_chat_steps_keep_the_dependency_and_put_the_prerequisite_first(monkeypatch):
    from orchestrator import Orchestrator
    from services.workflow_automation.manager import WorkflowAutomationManager

    tasks = [{**task, "inputs": {"command": task["action"]}} for task in _DEPENDENT_FIRST]
    answer = SimpleNamespace(tier_used=LLMTier.PRIMARY, content=json.dumps({"strategy": "sequential", "tasks": tasks}))
    monkeypatch.setattr("agents.llm_failsafe_agent.get_robust_llm_response", AsyncMock(return_value=answer))
    manager = object.__new__(WorkflowAutomationManager)
    manager.orchestrator = Orchestrator()
    manager.orchestrator._fetch_planning_context = AsyncMock(side_effect=lambda *_a, **_k: {})
    manager.orchestrator._strategy_planner._bind_skill_to_task = AsyncMock()
    manager.create_automated_workflow = AsyncMock(return_value="workflow-1")

    asyncio.run(manager.create_workflow_from_chat_request("g", "session-1"))

    first, second = manager.create_automated_workflow.await_args.kwargs["steps"]
    assert (first.command, second.command) == ("first", "second")
    assert second.dependencies == [first.step_id]


@pytest.mark.parametrize("reference, shown", [("nothing", "nothing"), ("task 9", ""), ("", "")])
def test_an_unread_reference_is_coded_without_a_number_that_would_read_as_a_step(reference, shown):
    specs = [_spec(ident="t1"), _spec([reference], ident="t2")]

    _, _, coded = map_plan_dependencies(specs, _IDS[:2])

    assert coded == [{"code": "unreadable_reference", "task_id": "g1", "reference": shown}]
