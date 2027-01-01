# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The plan preview and the active-workflow list answer for a plan the planner built (#24544)."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import orchestration
from api.schemas_workflows import WorkflowRequest
from orchestration.execution_strategies import StrategyRequestJudge, with_strategy_report
from orchestration.workflow_planning import StrategyPlanner
from orchestration.workflow_runner import WorkflowRunner
from orchestrator import Orchestrator
from skills.pending_skills import get_pending_skills_registry


class _Conductor(StrategyRequestJudge):
    """The orchestrator's planning side, holding one plan from the real builder."""

    def __init__(self, planner, plan):
        self._strategy_planner = planner
        self.active_workflows = {plan.plan_id: plan}
        self.create_workflow_plan = AsyncMock(return_value=plan)


async def _conductor(monkeypatch):
    planner = StrategyPlanner(agent_capabilities={})
    planner._bind_skill_to_task = AsyncMock()
    tasks = [{"id": "t1", "action": "fetch"}, {"id": "t2", "action": "sum", "dependencies": ["t1"]}]
    plan = await planner.build_workflow_plan(
        "g", {"strategy": "sequential", "tasks": tasks, "estimated_duration": 12.0}
    )
    plan.metadata["user_id"] = "alice"
    conductor = _Conductor(planner, plan)
    monkeypatch.setattr(orchestration, "_ORCHESTRATOR_AVAILABLE", True)
    monkeypatch.setattr(orchestration, "orchestrator", conductor)
    monkeypatch.setattr(orchestration, "admit_goal", lambda *_args: None)
    return conductor, plan


@pytest.mark.parametrize(
    "asked, used, reason",
    [
        (None, "sequential", None),
        ("parallel", "parallel", None),
        ("collaborative", "collaborative", None),
    ],
)
async def test_the_preview_answers_with_what_a_run_would_do(monkeypatch, asked, used, reason):
    conductor, plan = await _conductor(monkeypatch)
    request = WorkflowRequest(goal="g", strategy=asked)

    answer = await orchestration.create_workflow_plan(request, MagicMock(), {"user_id": "alice"})

    shown = json.loads(answer.body)["plan"]
    assert answer.status_code == 200 and shown["estimated_duration"] == 12.0
    assert shown["strategy"] == used and plan.metadata["requested_strategy"] == asked
    expected = {"asked": asked, "used": used, "reason": reason} if asked else None
    assert shown.get("strategy_request") == expected
    assert plan.plan_id not in conductor.active_workflows  # shown, never run, and not resumable


async def test_the_active_list_answers_for_a_built_plan(monkeypatch):
    await _conductor(monkeypatch)

    answer = await orchestration.get_active_workflows({"user_id": "alice"})

    (listed,) = json.loads(answer.body)["workflows"]
    assert (listed["estimated_duration"], listed["task_count"]) == (12.0, 2)


@pytest.mark.parametrize(
    "user, seen",
    [
        ({"user_id": "alice"}, ["mine"]),
        ({"user_id": "bob"}, ["theirs"]),
        ({"user_id": "carol", "role": "admin"}, ["mine", "theirs", "unowned"]),
    ],
    ids=["alice", "bob", "administrator"],
)
async def test_the_list_shows_your_own_workflows(monkeypatch, user, seen):
    conductor, plan = await _conductor(monkeypatch)
    conductor.active_workflows = {
        "mine": plan,
        "theirs": replace(plan, metadata={"user_id": "bob"}),
        "unowned": replace(plan, metadata={}),
    }

    answer = await orchestration.get_active_workflows(user)

    assert sorted(w["workflow_id"] for w in json.loads(answer.body)["workflows"]) == seen


async def test_the_preview_and_a_run_say_when_dependencies_were_not_understood(monkeypatch):
    conductor, plan = await _conductor(monkeypatch)
    plan.metadata["unreadable_dependencies"] = ["task 2: 'x'"]

    answer = await orchestration.create_workflow_plan(WorkflowRequest(goal="g"), MagicMock(), {"user_id": "alice"})

    assert json.loads(answer.body)["plan"]["dependencies_not_understood"] == ["task 2: 'x'"]
    assert with_strategy_report({}, plan) == {"dependencies_not_understood": ["task 2: 'x'"]}


@pytest.mark.parametrize("status, stays", [("pending", False), ("blocked", True)])
async def test_a_finished_run_leaves_the_active_plans_and_a_blocked_one_stays(monkeypatch, status, stays):
    _, plan = await _conductor(monkeypatch)
    plan.status = status
    active = {plan.plan_id: plan}
    runner = WorkflowRunner(MagicMock(), MagicMock(), active, AsyncMock(), AsyncMock())
    runner._publish_workflow_event = AsyncMock()
    runner._get_strategy_handler = MagicMock(return_value=MagicMock(execute_by_strategy=AsyncMock(return_value={})))
    runner._handle_workflow_execution_success = AsyncMock(return_value={"success": True})

    await runner.execute_workflow(plan)

    assert (plan.plan_id in active) is stays


async def test_a_blocked_preview_cannot_be_resumed(monkeypatch):
    conductor, plan = await _conductor(monkeypatch)
    registry = get_pending_skills_registry()
    pending = registry.register("intent", plan.plan_id, plan.tasks[0].task_id).pending_skill_id
    plan.tasks[0].pending_skill_id, plan.status = pending, "blocked"

    await orchestration.create_workflow_plan(WorkflowRequest(goal="g"), MagicMock(), {"user_id": "alice"})

    runner = WorkflowRunner(MagicMock(), MagicMock(), conductor.active_workflows, AsyncMock(), AsyncMock())
    assert await runner.try_resume_blocked_plan(plan.plan_id) == {"resumed": False, "reason": "plan_not_found"}
    assert registry.get(pending) is None


async def test_the_created_plan_records_who_asked_for_it(monkeypatch):
    _, plan = await _conductor(monkeypatch)
    plan.metadata.pop("user_id")
    host = SimpleNamespace(
        _fetch_planning_context=AsyncMock(return_value={}),
        _generate_single_plan=AsyncMock(return_value=plan),
        _select_best_plan=AsyncMock(return_value=plan),
        active_workflows={},
    )

    await Orchestrator.create_workflow_plan(host, "g", {"user_id": "alice"})

    assert plan.metadata["user_id"] == "alice" and host.active_workflows == {plan.plan_id: plan}
