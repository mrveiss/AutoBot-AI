# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The order warnings reach every place an approver decides, and a skipped step is named by code (#24553)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from services.workflow_automation import routes
from services.workflow_automation.messaging import _frame, unmet_prerequisite_notice
from services.workflow_automation.models import (
    ActiveWorkflow,
    PlanApprovalRequest,
    WorkflowStep,
    WorkflowStepStatus,
)
from services.workflow_automation.order_warning_details import MAX_ORDER_DETAILS, dependency_warning

_USER = {"user_id": "u-1", "role": "admin"}
_MISSING = {"code": "prerequisite_not_offered", "step_id": "step_2", "prerequisite": "do b"}
_UNREAD = {
    "code": "dependencies_not_understood",
    "details": [{"code": "unreadable_reference", "step": 2, "reference": "x"}],
}


def _workflow() -> ActiveWorkflow:
    steps = [
        WorkflowStep(step_id="step_1", command="ls", description="fetch"),
        WorkflowStep(step_id="step_2", command="ls", description="sum", dependencies=["step_1"]),
    ]
    return ActiveWorkflow("wf-1", "n", "d", "s", steps, owner_id="u-1", order_warnings=[_MISSING, _UNREAD])


def _approval(workflow: ActiveWorkflow) -> PlanApprovalRequest:
    return PlanApprovalRequest("wf-1", "p", 2, workflow.steps, order_warnings=workflow.order_warnings)


class _Manager:
    def __init__(self, workflow: ActiveWorkflow):
        self.active_workflows = {workflow.workflow_id: workflow}
        self.completed_workflows: dict = {}

    def get_workflow_status(self, workflow_id):
        return self.active_workflows[workflow_id].to_status_dict()

    def get_pending_approval(self, workflow_id):
        return _approval(self.active_workflows[workflow_id])


@pytest.fixture
def client(monkeypatch):
    manager = _Manager(_workflow())
    monkeypatch.setattr(routes, "get_workflow_manager", lambda: manager)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.get_current_user] = lambda: dict(_USER)
    return TestClient(app, raise_server_exceptions=False)


def test_the_status_route_gives_each_step_its_own_and_the_plan_wide_warnings(client):
    steps = client.get("/workflow_status/wf-1").json()["workflow"]["steps"]

    assert [step["order_warnings"] for step in steps] == [[_UNREAD], [_MISSING, _UNREAD]]


def test_the_pending_approval_route_carries_the_warnings(client):
    approval = client.get("/pending_approval/wf-1").json()["approval"]

    assert approval["order_warnings"] == [_MISSING, _UNREAD]


def test_the_plan_frame_carries_the_warnings():
    plan = _approval(_workflow()).to_presentation_dict()

    frame = _frame({"type": "workflow_plan_presented", "workflow_id": "wf-1", "plan": plan})

    assert frame["plan"]["order_warnings"] == [_MISSING, _UNREAD]


def test_the_skip_notice_frame_names_the_step_and_what_it_waited_for_by_code():
    workflow = _workflow()
    workflow.steps[0].status = WorkflowStepStatus.SKIPPED

    frame = _frame(unmet_prerequisite_notice(workflow, workflow.steps[1]))

    assert (frame["reason_code"], frame["step_name"], frame["missing_steps"]) == (
        "prerequisite_not_completed",
        "sum",
        ["fetch"],
    )
    assert frame["reason"] == "step_2 (sum) needs step_1 (fetch), which did not complete"


def test_unread_dependencies_name_shown_steps_by_number_and_others_by_name():
    coded = [
        {"code": "unreadable_reference", "task_id": "t-a", "reference": "x"},
        {"code": "cycle", "task_ids": ["t-a", "t-b"]},
    ]

    warning = dependency_warning(coded, 2, {"t-a": 1}, {"t-a": "fetch", "t-b": "sum"})

    assert warning["details"] == [
        {"code": "unreadable_reference", "step": 1, "reference": "x"},
        {"code": "cycle", "steps": [1], "names": ["sum"]},
    ]
    assert "more" not in warning


def test_an_unbounded_list_is_cut_and_says_how_many_were_left_out():
    count = MAX_ORDER_DETAILS + 3
    ids = [f"t-{i}" for i in range(count)]
    actions = {task_id: task_id for task_id in ids}
    coded = [{"code": "unreadable_reference", "task_id": task_id, "reference": "x"} for task_id in ids]
    coded[0] = {"code": "cycle", "task_ids": ids}

    warning = dependency_warning(coded, count, {}, actions)

    assert len(warning["details"]) == MAX_ORDER_DETAILS and warning["more"] == 3
    assert len(warning["details"][0]["names"]) == MAX_ORDER_DETAILS and warning["details"][0]["more"] == 3


@pytest.mark.parametrize("action, shown", [(None, ""), (7, "7")])
def test_a_task_whose_name_is_no_text_does_not_break_the_warning(action, shown):
    coded = [
        {"code": "unreadable_reference", "task_id": "t-0", "reference": "x"},
        {"code": "cycle", "task_ids": ["t-0"]},
    ]

    details = dependency_warning(coded, 2, {}, {"t-0": action})["details"]

    assert details[0]["name"] == shown and details[1]["names"] == [shown]
