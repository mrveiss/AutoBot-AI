# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A notice of the workflow service reaches the builder of the workflow's owner, and nobody else (#24505).

The real manager, executor and messenger run, with a stand-in socket claimed as ``workflow_ws``
claims it. The confirmation frame asserted here is the one
``useWorkflowBuilder.socketNotices.test.ts`` turns into the notice on the page.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.websockets import WebSocketState

from . import executor as executor_module
from . import live_progress, messaging
from .manager import WorkflowAutomationManager
from .models import ActiveWorkflow, WorkflowStep, WorkflowStepStatus

BOUND_SECONDS = 20
SESSION = "session_1"
ALICE = {"username": "alice", "user_id": "u-alice", "role": "user"}
BOB = {"username": "bob", "user_id": "u-bob", "role": "user"}
ADMIN = {"username": "root", "user_id": "u-root", "role": "admin"}
COMMAND = "systemctl restart nginx"
OUTPUT = "output-of-the-command"


class _Socket:
    client_state = WebSocketState.CONNECTED

    def __init__(self, send=None):
        self.frames = []
        self.send_json = send or AsyncMock(side_effect=self.frames.append)
        self.close = AsyncMock()


def _claim(manager, user, socket=None):
    socket = socket or _Socket()
    assert manager.messenger.claim_session(SESSION, socket, user["username"], user)
    return socket


def _workflow(owner_id="u-alice"):
    step = WorkflowStep(step_id="s1", command=COMMAND, description="Restart service", explanation="why")
    return ActiveWorkflow(
        workflow_id="wf-1", name="n", description="d", session_id=SESSION, steps=[step], owner_id=owner_id
    )


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setattr(executor_module, "TimingConstants", SimpleNamespace(SERVICE_STARTUP_DELAY=0, STANDARD_DELAY=0))
    monkeypatch.setattr(live_progress, "publish_event", AsyncMock())
    built = WorkflowAutomationManager()
    built.executor.step_evaluator.judges_enabled = False
    built.executor.step_approvals = SimpleNamespace(file=AsyncMock(), withdraw=AsyncMock())
    result = {"exit_code": 0, "stdout": OUTPUT, "stderr": ""}
    monkeypatch.setattr(built.executor, "_execute_command", AsyncMock(return_value=result))
    return built


async def _park(manager, workflow):
    manager.active_workflows[workflow.workflow_id] = workflow
    async with asyncio.timeout(BOUND_SECONDS):
        await manager.executor.process_next_step(workflow, manager.active_workflows)


async def _delivered(manager, socket):
    async with asyncio.timeout(BOUND_SECONDS):
        await manager.messenger.drain()
    return socket.frames


CONFIRMATION = {
    "type": "step_confirmation_required",
    "workflow_id": "wf-1",
    "step_id": "s1",
    "step_data": {"description": "Restart service"},
}


@pytest.mark.parametrize("user", [ALICE, ADMIN], ids=["owner", "admin"])
async def test_a_waiting_step_reaches_the_builder_without_its_command(manager, user):
    socket = _claim(manager, user)
    await _park(manager, _workflow())

    assert await _delivered(manager, socket) == [CONFIRMATION]


async def test_a_second_person_who_holds_the_named_session_gets_nothing(manager):
    """The session id is whatever the creating request said, here a session another person claimed."""
    socket = _claim(manager, BOB)
    await _park(manager, _workflow())

    assert await _delivered(manager, socket) == []
    assert await manager.messenger.send_message(SESSION, {"type": "workflow_paused", "workflow_id": "wf-1"}) is False


async def test_send_message_says_whether_the_notice_was_handed_over(manager):
    manager.active_workflows["wf-1"] = _workflow()
    notice = {"type": "workflow_paused", "workflow_id": "wf-1"}
    assert await manager.messenger.send_message(SESSION, notice) is False  # no socket

    socket = _claim(manager, ALICE)
    assert await manager.messenger.send_message(SESSION, notice) is True
    assert await _delivered(manager, socket) == [notice]
    assert await manager.messenger.send_message(SESSION, {**notice, "workflow_id": "unknown"}) is False

    socket.client_state = WebSocketState.DISCONNECTED
    assert await manager.messenger.send_message(SESSION, notice) is False


async def test_the_log_names_the_kind_and_ids_only(manager, monkeypatch):
    log = MagicMock()
    monkeypatch.setattr(messaging, "logger", log)
    _claim(manager, ALICE)
    await _park(manager, _workflow())

    written = str(log.mock_calls)
    assert "step_confirmation_required" in written and "wf-1" in written and SESSION in written
    assert COMMAND not in written and "Restart service" not in written


async def test_a_failed_step_is_told_without_its_error_text(manager):
    manager.executor._execute_command.side_effect = RuntimeError(OUTPUT)
    socket = _claim(manager, ALICE)
    workflow = _workflow()
    await _park(manager, workflow)
    async with asyncio.timeout(BOUND_SECONDS):
        await manager.executor.approve_and_execute_step(workflow, "s1", manager.active_workflows)

    frames = await _delivered(manager, socket)
    assert frames[-1] == {"type": "step_failed", "workflow_id": "wf-1", "step_id": "s1"}
    assert OUTPUT not in str(frames)


async def test_an_unread_judge_is_named_by_its_code_not_its_error(manager):
    manager.executor.step_evaluator.judges_enabled = True
    manager.executor.step_evaluator.evaluate_step = AsyncMock(
        return_value={"should_proceed": False, "reason": f"Held: {OUTPUT}", "degradation": "judge_unavailable"}
    )
    socket = _claim(manager, ALICE)
    await _park(manager, _workflow())

    assert (await _delivered(manager, socket))[0]["reason"] == "judge_unavailable"


async def test_the_start_of_a_run_carries_no_command(manager):
    socket = _claim(manager, ALICE)
    workflow = _workflow()
    manager.active_workflows["wf-1"] = workflow
    start = {"type": "start_workflow", "workflow": {"id": "wf-1", "steps": [{"command": COMMAND}]}}
    assert await manager.messenger.send_message(SESSION, start) is True

    assert await _delivered(manager, socket) == [{"type": "start_workflow", "workflow_id": "wf-1"}]


async def test_a_socket_that_stops_reading_does_not_hold_the_run(manager):
    release = asyncio.Event()

    async def _hang(_frame):
        await release.wait()

    _claim(manager, ALICE, _Socket(send=_hang))
    workflow = _workflow()
    await _park(manager, workflow)  # bounded: returns while the send is still pending

    assert workflow.steps[0].status == WorkflowStepStatus.WAITING_APPROVAL
    release.set()


async def test_a_socket_whose_send_fails_is_released_and_the_run_goes_on(manager):
    socket = _claim(manager, ALICE, _Socket(send=AsyncMock(side_effect=ConnectionError("gone"))))
    workflow = _workflow()
    await _park(manager, workflow)
    async with asyncio.timeout(BOUND_SECONDS):
        while not socket.close.await_count:
            await asyncio.sleep(0)

    assert workflow.steps[0].status == WorkflowStepStatus.WAITING_APPROVAL
    assert SESSION not in manager.messenger.terminal_sessions
    assert manager.messenger.session_principals == {}
