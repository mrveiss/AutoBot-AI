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
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest
from starlette.websockets import WebSocketDisconnect, WebSocketState

from . import executor as executor_module
from . import live_progress, messaging, ws_endpoint
from .manager import WorkflowAutomationManager
from .models import ActiveWorkflow, StepNotAwaitingApproval, WorkflowStep, WorkflowStepStatus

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


def _sent(notice):
    """*notice* as a socket receives it: with the id the page knows a repeat by."""
    return {**notice, "notice_id": ANY}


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


async def _until(condition):
    async with asyncio.timeout(BOUND_SECONDS):
        while not condition():
            await asyncio.sleep(0)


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

    assert await _delivered(manager, socket) == [_sent(CONFIRMATION)]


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
    assert await _delivered(manager, socket) == [_sent(notice)]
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
    assert frames[-1] == _sent({"type": "step_failed", "workflow_id": "wf-1", "step_id": "s1"})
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

    assert await _delivered(manager, socket) == [_sent({"type": "start_workflow", "workflow_id": "wf-1"})]


async def test_a_socket_that_stops_reading_does_not_hold_the_run(manager):
    release = asyncio.Event()

    async def _hang(_frame):
        await release.wait()

    socket = _Socket(send=AsyncMock(side_effect=_hang))
    _claim(manager, ALICE, socket)
    workflow = _workflow()
    await _park(manager, workflow)  # bounded: returns while the send is still pending
    await _until(lambda: socket.send_json.await_count)

    assert workflow.steps[0].status == WorkflowStepStatus.WAITING_APPROVAL
    release.set()


async def test_a_socket_whose_send_fails_is_released_and_the_run_goes_on(manager):
    socket = _claim(manager, ALICE, _Socket(send=AsyncMock(side_effect=ConnectionError("gone"))))
    workflow = _workflow()
    await _park(manager, workflow)
    await _until(lambda: socket.close.await_count)

    assert workflow.steps[0].status == WorkflowStepStatus.WAITING_APPROVAL
    assert SESSION not in manager.messenger.terminal_sessions
    assert manager.messenger.session_principals == {}


PAUSED = {"type": "workflow_paused", "workflow_id": "wf-1"}


async def test_claiming_again_retires_the_old_socket_and_its_sender(manager):
    manager.active_workflows["wf-1"] = _workflow()
    old = _claim(manager, ALICE)
    assert await manager.messenger.send_message(SESSION, PAUSED) is True
    assert await _delivered(manager, old) == [_sent(PAUSED)]
    old_sender = manager.messenger._senders[SESSION][1]

    new = _claim(manager, ALICE)
    assert old_sender.closed is True
    manager.messenger.release_session(SESSION, old)  # the old socket's disconnect arrives late
    await manager.messenger._drop(SESSION, old)  # and so does a failure of its send

    assert manager.messenger.terminal_sessions[SESSION] is new
    assert await manager.messenger.send_message(SESSION, PAUSED) is True
    assert await _delivered(manager, new) == [_sent(PAUSED)]
    assert old.frames == [_sent(PAUSED)]


async def test_a_full_queue_drops_the_slot(manager, monkeypatch):
    monkeypatch.setattr("events.client_sender.CLIENT_QUEUE_MAX", 1)
    manager.active_workflows["wf-1"] = _workflow()
    socket = _claim(manager, ALICE)

    # No await yields to the writer between these, so the second finds the queue full.
    assert await manager.messenger.send_message(SESSION, PAUSED) is True
    assert await manager.messenger.send_message(SESSION, PAUSED) is False
    await _until(lambda: socket.close.await_count)

    assert SESSION not in manager.messenger.terminal_sessions
    assert manager.messenger.session_principals == {}


class _ClientSocket(_Socket):
    """A socket as ``serve_workflow_socket`` uses it: what the client sends is put in ``incoming``."""

    def __init__(self):
        super().__init__()
        self.incoming = asyncio.Queue()

    async def receive_text(self):
        item = await self.incoming.get()
        if isinstance(item, Exception):
            raise item
        return json.dumps(item)


@asynccontextmanager
async def _served(manager, monkeypatch):
    """The endpoint's loop over a signed-in socket; leaving the block disconnects the client."""
    monkeypatch.setattr(ws_endpoint, "open_authenticated_ws", AsyncMock(return_value=ALICE))
    socket = _ClientSocket()
    serving = asyncio.create_task(ws_endpoint.serve_workflow_socket(socket, SESSION, manager))
    await _until(lambda: SESSION in manager.messenger.terminal_sessions)
    yield socket
    socket.incoming.put_nowait(WebSocketDisconnect(code=1000))
    async with asyncio.timeout(BOUND_SECONDS):
        await serving
    assert SESSION not in manager.messenger.terminal_sessions


async def test_a_socket_served_by_the_endpoint_receives_the_notice(manager, monkeypatch):
    async with _served(manager, monkeypatch) as socket:
        await _park(manager, _workflow())
        assert await _delivered(manager, socket) == [_sent(CONFIRMATION)]


@pytest.mark.parametrize("error", [StepNotAwaitingApproval(OUTPUT), RuntimeError(OUTPUT)], ids=["stale", "advance"])
async def test_a_failing_control_is_answered_and_the_socket_stays(manager, monkeypatch, error):
    manager.active_workflows["wf-1"] = _workflow()
    control = AsyncMock(side_effect=[error, True])
    monkeypatch.setattr(manager, "handle_workflow_control", control)
    message = {"type": "automation_control", "workflow_id": "wf-1", "action": "approve_step"}

    async with _served(manager, monkeypatch) as socket:
        socket.incoming.put_nowait(message)
        socket.incoming.put_nowait(message)
        await _until(lambda: control.await_count == 2)  # the loop read on past the failure

        assert socket.frames == [
            {
                "type": "automation_control_refused",
                "workflow_id": "wf-1",
                "action": "approve_step",
                "reason": "failed",
                "notice_id": ANY,
            }
        ]
        assert await manager.messenger.send_message(SESSION, PAUSED) is True
        assert (await _delivered(manager, socket))[-1] == _sent(PAUSED)
