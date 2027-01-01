# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A listed workflow tells its live channel about each step and its end (#24500).

The real manager, controller and executor run; the edges are stubbed: the command runner, the
session messenger, the approvals inbox and the event bus.
"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.live_events import _authorize_resource_channel
from events.bus import PersistStrategy

from . import executor as executor_module
from . import live_progress, routes
from .manager import WorkflowAutomationManager
from .models import ActiveWorkflow, WorkflowControlRequest, WorkflowStep, WorkflowStepStatus
from .read_routes import get_active_workflows

BOUND_SECONDS = 20
ALICE = {"username": "alice", "user_id": "u-alice", "role": "user"}
BOB = {"username": "bob", "user_id": "u-bob", "role": "user"}
ADMIN = {"username": "root", "user_id": "u-root", "role": "admin"}
COMMAND = "systemctl restart nginx"
OUTPUT = "output-of-the-command"


def _workflow(workflow_id="wf-1", owner_id="u-alice", steps=1):
    return ActiveWorkflow(
        workflow_id=workflow_id,
        name="n",
        description="d",
        session_id="s-no-browser",
        steps=[WorkflowStep(step_id=f"s{i}", command=COMMAND, description="Restart") for i in range(1, steps + 1)],
        owner_id=owner_id,
    )


@pytest.fixture
def published(monkeypatch):
    events = []

    async def _publish(channel, event_type, payload, *, persist):
        events.append((channel, event_type, payload, persist))

    monkeypatch.setattr(live_progress, "publish_event", _publish)
    return events


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setattr(executor_module, "TimingConstants", SimpleNamespace(SERVICE_STARTUP_DELAY=0, STANDARD_DELAY=0))
    built = WorkflowAutomationManager()
    messenger = SimpleNamespace(send_message=AsyncMock(return_value=True), terminal_sessions={})
    built.messenger = built.executor.messenger = built.controller.messenger = messenger
    built.executor.step_evaluator.judges_enabled = False
    built.executor.step_approvals = SimpleNamespace(file=AsyncMock(), withdraw=AsyncMock())
    result = {"exit_code": 0, "stdout": OUTPUT, "stderr": ""}
    monkeypatch.setattr(built.executor, "_execute_command", AsyncMock(return_value=result))
    routes.get_workflow_manager.set_for_test(built)
    yield built
    routes.get_workflow_manager.reset()


async def _park(manager, workflow):
    manager.active_workflows[workflow.workflow_id] = workflow
    await manager.executor.process_next_step(workflow, manager.active_workflows)


async def _control(manager, action, step_id=None, workflow_id="wf-1"):
    request = WorkflowControlRequest(workflow_id=workflow_id, action=action, step_id=step_id)
    async with asyncio.timeout(BOUND_SECONDS):
        return await manager.handle_workflow_control(request)


async def _names(manager, published):
    async with asyncio.timeout(BOUND_SECONDS):
        await manager.executor.live.drain()
    return [event_type for _, event_type, _, _ in published]


async def test_a_listed_workflow_reports_its_step_and_its_end_in_order(manager, published):
    await _park(manager, _workflow())
    listed = await get_active_workflows(current_user=ALICE)
    assert [w["workflow_id"] for w in listed["workflows"]] == ["wf-1"]

    await _control(manager, "approve_step", "s1")

    assert await _names(manager, published) == [
        "workflow_approval_required",
        "workflow_step_started",
        "workflow_step_completed",
        "workflow_completed",
    ]
    assert {(channel, persist) for channel, _, _, persist in published} == {("workflow:wf-1", PersistStrategy.REDIS)}
    step = {"workflow_id": "wf-1", "total_steps": 1, "step_id": "s1", "step_index": 0}
    assert published[1][2] == {**step, "status": "executing"}
    assert published[2][2] == {**step, "status": "completed"}
    assert published[3][2] == {"workflow_id": "wf-1", "total_steps": 1, "status": "completed"}
    assert COMMAND not in str(published) and OUTPUT not in str(published)


async def test_a_failing_step_reports_the_workflow_failed_without_the_error_text(manager, published):
    manager.executor._execute_command.side_effect = RuntimeError(OUTPUT)
    await _park(manager, _workflow())
    await _control(manager, "approve_step", "s1")

    assert (await _names(manager, published))[-2:] == ["workflow_step_started", "workflow_failed"]
    assert published[-1][2]["status"] == "failed" and published[-1][2]["step_id"] == "s1"
    assert OUTPUT not in str(published)


async def test_a_cancel_is_reported(manager, published):
    await _park(manager, _workflow())
    await _control(manager, "cancel")

    assert (await _names(manager, published))[-1] == "workflow_cancelled"
    assert published[-1][2] == {"workflow_id": "wf-1", "total_steps": 1, "status": "cancelled"}


async def test_a_skipped_step_is_reported_as_not_approved(manager, published):
    await _park(manager, _workflow(steps=2))
    await _control(manager, "skip_step", "s1")

    assert await _names(manager, published) == [
        "workflow_approval_required",
        "workflow_approval",
        "workflow_approval_required",
    ]
    assert published[1][2]["approved"] is False and published[1][2]["status"] == "skipped"
    assert published[2][2]["step_index"] == 1


async def test_a_failing_publisher_does_not_break_the_run(manager, monkeypatch):
    publish = AsyncMock(side_effect=ConnectionError("bus down"))
    monkeypatch.setattr(live_progress, "publish_event", publish)
    workflow = _workflow()
    await _park(manager, workflow)
    assert await _control(manager, "approve_step", "s1") is True
    async with asyncio.timeout(BOUND_SECONDS):
        await manager.executor.live.drain()

    assert workflow.steps[0].status == WorkflowStepStatus.COMPLETED
    assert "wf-1" in manager.completed_workflows
    assert publish.await_count == 4


async def test_a_publisher_that_hangs_does_not_hold_the_run(manager, monkeypatch):
    release = asyncio.Event()

    async def _hang(*args, **kwargs):
        await release.wait()

    monkeypatch.setattr(live_progress, "publish_event", _hang)
    workflow = _workflow()
    await _park(manager, workflow)
    assert await _control(manager, "approve_step", "s1") is True
    assert "wf-1" in manager.completed_workflows  # reached while no publish has returned
    release.set()
    async with asyncio.timeout(BOUND_SECONDS):
        await manager.executor.live.drain()


async def test_a_step_that_fails_after_a_cancel_does_not_report_the_workflow_failed(manager, published):
    async def _cancel_then_fail(*_args):
        await manager.cancel_workflow("wf-1")
        raise RuntimeError(OUTPUT)

    manager.executor._execute_command.side_effect = _cancel_then_fail
    workflow = _workflow()
    await _park(manager, workflow)
    await _control(manager, "approve_step", "s1")

    names = await _names(manager, published)
    assert workflow.steps[0].status == WorkflowStepStatus.FAILED
    assert names[-1] == "workflow_cancelled" and "workflow_failed" not in names


async def test_a_step_with_an_unmet_dependency_is_reported_as_not_approved(manager, published):
    workflow = _workflow()
    workflow.steps[0].dependencies = ["never-ran"]
    await _park(manager, workflow)

    assert await _names(manager, published) == ["workflow_approval", "workflow_completed"]
    assert published[0][2]["approved"] is False and published[0][2]["status"] == "skipped"


async def test_a_step_the_judge_rejects_reports_the_workflow_failed(manager, published):
    manager.executor.step_evaluator.judges_enabled = True
    manager.executor.step_evaluator.evaluate_step = AsyncMock(return_value={"should_proceed": False})
    await _park(manager, _workflow())

    assert await _names(manager, published) == ["workflow_failed"]
    assert published[0][2]["step_id"] == "s1" and published[0][2]["status"] == "failed"


async def test_an_error_past_a_finished_step_leaves_it_completed_and_is_raised(manager, published):
    """The second step's approval filing fails while the first step's approve is still running."""
    manager.executor.step_approvals.file.side_effect = [None, RuntimeError("inbox down")]
    workflow = _workflow(steps=2)
    await _park(manager, workflow)

    with pytest.raises(RuntimeError, match="inbox down"):
        await _control(manager, "approve_step", "s1")

    assert workflow.steps[0].status == WorkflowStepStatus.COMPLETED
    assert workflow.steps[0].execution_result["stdout"] == OUTPUT
    assert workflow.is_paused is False
    assert "workflow_failed" not in await _names(manager, published)


async def test_output_over_budget_still_fails_the_step(manager, published):
    manager.executor.cost_tracker.check_output_budget = MagicMock(return_value=False)
    workflow = _workflow()
    await _park(manager, workflow)
    await _control(manager, "approve_step", "s1")

    assert workflow.steps[0].status == WorkflowStepStatus.FAILED
    assert (await _names(manager, published))[-1] == "workflow_failed"


@pytest.fixture
def every_grant(monkeypatch):
    """A permission store that grants everything: a held workflow must not be decided by it."""
    service = MagicMock()
    service.check_permission = AsyncMock(return_value=True)

    @asynccontextmanager
    async def _session():
        yield MagicMock()

    monkeypatch.setattr("api.live_events.WorkflowPermissionService", MagicMock(return_value=service))
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: _session)
    return service


@pytest.mark.parametrize("finished", [False, True])
@pytest.mark.parametrize("user,allowed", [(ALICE, True), (BOB, False), (ADMIN, True)])
async def test_the_channel_of_a_held_workflow_follows_the_status_rule(manager, every_grant, finished, user, allowed):
    store = manager.completed_workflows if finished else manager.active_workflows
    store["wf-1"] = _workflow()

    assert await _authorize_resource_channel("workflow:wf-1", user) is allowed
    every_grant.check_permission.assert_not_awaited()


async def test_a_socket_principal_without_a_user_id_is_the_owner_the_http_one_records(manager, every_grant):
    """HTTP records ``sub``, which is the username when the token has neither; the socket has no ``sub``."""
    manager.active_workflows["wf-1"] = _workflow(owner_id="carol")

    assert await _authorize_resource_channel("workflow:wf-1", {"username": "carol", "role": "user"}) is True
    assert await _authorize_resource_channel("workflow:wf-1", {"username": "dave", "role": "user"}) is False


async def test_a_workflow_with_no_owner_is_for_administrators_only(manager, every_grant):
    manager.active_workflows["wf-1"] = _workflow(owner_id=None)

    assert await _authorize_resource_channel("workflow:wf-1", ALICE) is False
    assert await _authorize_resource_channel("workflow:wf-1", ADMIN) is True


async def test_an_id_the_service_does_not_hold_is_still_decided_by_the_permission_rows(manager, every_grant):
    assert await _authorize_resource_channel("workflow:stored-elsewhere", ALICE) is True
    every_grant.check_permission.assert_awaited_once_with("u-alice", "stored-elsewhere", "view")
