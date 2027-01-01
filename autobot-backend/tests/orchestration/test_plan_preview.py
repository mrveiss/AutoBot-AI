# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The plan preview and the active-workflow list answer for a plan the planner built (#24544)."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import orchestration
from api.schemas_workflows import WorkflowRequest
from orchestration.execution_strategies import StrategyRequestJudge
from orchestration.workflow_planning import StrategyPlanner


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
        ("collaborative", "sequential", "collaborative_ignores_dependencies"),
    ],
)
async def test_the_preview_answers_with_what_a_run_would_do(monkeypatch, asked, used, reason):
    _, plan = await _conductor(monkeypatch)
    request = WorkflowRequest(goal="g", strategy=asked)

    answer = await orchestration.create_workflow_plan(request, MagicMock(), {"user_id": "alice"})

    shown = json.loads(answer.body)["plan"]
    assert answer.status_code == 200 and shown["estimated_duration"] == 12.0
    assert shown["strategy"] == used and plan.metadata["requested_strategy"] == asked
    expected = {"asked": asked, "used": used, "reason": reason} if asked else None
    assert shown.get("strategy_request") == expected


async def test_the_active_list_answers_for_a_built_plan(monkeypatch):
    await _conductor(monkeypatch)

    answer = await orchestration.get_active_workflows({"user_id": "alice"})

    (listed,) = json.loads(answer.body)["workflows"]
    assert (listed["estimated_duration"], listed["task_count"]) == (12.0, 2)
