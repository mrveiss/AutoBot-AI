# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The workflow read routes serve a real workflow, scoped to its owner (#19806).

The workflow is created through a real ``WorkflowAutomationManager``, the store the executor
writes, not a hand-built dict: the legacy ``/api/workflow`` routes read a dict nothing writes
and 404 for every such workflow.
"""

import asyncio

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from auth_middleware import get_current_user

from . import routes
from .manager import WorkflowAutomationManager
from .models import AutomationMode, WorkflowStep, WorkflowStepStatus

ALICE = {"username": "alice", "user_id": "u-alice", "role": "user"}
BOB = {"username": "bob", "user_id": "u-bob", "role": "user"}
ADMIN = {"username": "root", "user_id": "u-root", "role": "admin"}


def _steps() -> list[WorkflowStep]:
    return [WorkflowStep(step_id=f"s{i}", command=f"echo {i}", description=f"step {i}") for i in (1, 2, 3)]


@pytest.fixture
def manager(monkeypatch):
    manager = WorkflowAutomationManager()
    monkeypatch.setattr(routes, "get_workflow_manager", lambda: manager)
    return manager


def _create(manager, owner_id="u-alice") -> str:
    return asyncio.run(
        manager.create_automated_workflow(
            name="n",
            description="d",
            steps=_steps(),
            session_id="s-1",
            automation_mode=AutomationMode.SEMI_AUTOMATIC,
            owner_id=owner_id,
        )
    )


def _client(caller: dict) -> TestClient:
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_current_user] = lambda: caller
    return TestClient(app, raise_server_exceptions=False)


def test_a_real_workflow_is_found_with_its_progress(manager):
    workflow_id = _create(manager)
    response = _client(ALICE).get(f"/workflow_progress/{workflow_id}")
    assert response.status_code == 200
    body = response.json()
    assert (body["current_step"], body["total_steps"], body["progress"]) == (1, 3, 0.0)
    assert body["current_step_info"]["step_id"] == "s1"
    assert body["status"] == "pending"


def test_progress_advances_when_a_step_completes(manager):
    workflow_id = _create(manager)
    workflow = manager.active_workflows[workflow_id]
    workflow.steps[0].status = WorkflowStepStatus.COMPLETED
    workflow.current_step_index = 1  # what the executor does when a step finishes
    body = _client(ALICE).get(f"/workflow_progress/{workflow_id}").json()
    assert (body["current_step"], body["progress"]) == (2, pytest.approx(1 / 3))
    assert body["current_step_info"]["step_id"] == "s2"


def test_a_finished_workflow_is_its_last_step_of_its_total_never_past_it(manager):
    workflow_id = _create(manager)
    workflow = manager.active_workflows[workflow_id]
    for step in workflow.steps:
        step.status = WorkflowStepStatus.COMPLETED
    workflow.current_step_index = 3  # the executor moves past the last step when it ends
    body = _client(ALICE).get(f"/workflow_progress/{workflow_id}").json()
    assert (body["current_step"], body["total_steps"], body["progress"]) == (3, 3, 1.0)
    assert body["current_step_info"] is None


def test_a_skipped_step_counts_as_done_and_leaves_the_remaining_estimate(manager):
    workflow_id = _create(manager)
    workflow = manager.active_workflows[workflow_id]
    workflow.steps[0].status = WorkflowStepStatus.SKIPPED
    workflow.current_step_index = 1
    expected = sum(s.estimated_duration for s in workflow.steps[1:])
    body = _client(ALICE).get(f"/workflow_progress/{workflow_id}").json()
    assert (body["current_step"], body["progress"]) == (2, pytest.approx(1 / 3))
    assert body["estimated_remaining"] == f"{expected:.0f}s"


@pytest.mark.parametrize("path", ["/workflow_progress/{}", "/step_approvals/{}"])
def test_another_users_workflow_is_a_403_and_an_admin_may_read_it(manager, path):
    url = path.format(_create(manager))
    assert _client(BOB).get(url).status_code == 403
    assert _client(ADMIN).get(url).status_code == 200


@pytest.mark.parametrize("path", ["/workflow_progress/nope", "/step_approvals/nope"])
def test_an_unknown_workflow_is_a_404(manager, path):
    assert _client(ALICE).get(path).status_code == 404


def test_step_approvals_list_only_the_steps_waiting(manager):
    workflow_id = _create(manager)
    steps = manager.active_workflows[workflow_id].steps
    assert _client(ALICE).get(f"/step_approvals/{workflow_id}").json()["pending_approvals"] == []
    steps[1].status = WorkflowStepStatus.WAITING_APPROVAL
    steps[2].status = WorkflowStepStatus.COMPLETED
    body = _client(ALICE).get(f"/step_approvals/{workflow_id}").json()
    assert [p["step_id"] for p in body["pending_approvals"]] == ["s2"]
    assert body["pending_approvals"][0]["action"] == "echo 2"


def test_the_listings_show_a_user_only_their_own_workflows(manager):
    mine, theirs = _create(manager, "u-alice"), _create(manager, "u-bob")
    ids = lambda c, p: {w["workflow_id"] for w in c.get(p).json()["workflows"]}  # noqa: E731
    assert ids(_client(ALICE), "/active_workflows") == {mine}
    assert ids(_client(ADMIN), "/active_workflows") == {mine, theirs}
    manager.archive_completed_workflow(theirs)
    assert ids(_client(ALICE), "/completed_workflows") == set()
    assert ids(_client(BOB), "/completed_workflows") == {theirs}


def _listed(caller: dict, workflow_id: str) -> dict:
    workflows = _client(caller).get("/active_workflows").json()["workflows"]
    return next(w for w in workflows if w["workflow_id"] == workflow_id)


def test_the_listing_entry_advances_with_the_workflow(manager):
    """#23002 AC1: the listing reads ``current_step`` from the ActiveWorkflow the executor advances."""
    workflow_id = _create(manager)
    assert (_listed(ALICE, workflow_id)["current_step"], _listed(ALICE, workflow_id)["total_steps"]) == (1, 3)
    workflow = manager.active_workflows[workflow_id]
    workflow.steps[0].status = WorkflowStepStatus.COMPLETED
    workflow.current_step_index = 1  # what the executor does when a step finishes
    entry = _listed(ALICE, workflow_id)
    assert (entry["current_step"], entry["total_steps"]) == (2, 3)
    assert [s["status"] for s in entry["steps"]] == ["completed", "pending", "pending"]


def test_a_finished_workflow_in_the_listing_is_its_last_step_never_past_it(manager):
    """The executor moves the index past the last step; the listing agrees with /workflow_progress."""
    workflow_id = _create(manager)
    workflow = manager.active_workflows[workflow_id]
    for step in workflow.steps:
        step.status = WorkflowStepStatus.COMPLETED
    workflow.current_step_index = 3
    entry = _listed(ALICE, workflow_id)
    progress = _client(ALICE).get(f"/workflow_progress/{workflow_id}").json()
    assert (
        (entry["current_step"], entry["total_steps"]) == (3, 3) == (progress["current_step"], progress["total_steps"])
    )
