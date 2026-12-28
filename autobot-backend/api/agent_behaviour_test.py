# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.agent`` goal, pause, resume, approval and command routes (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch76AgentMigrations`` and ``TestBatch77AgentMigrations``
(``receive_goal``, ``pause_agent_api``, ``resume_agent_api``, ``command_approval``, ``execute_command``). A failing
collaborator is a fixed 500 envelope (``AGENT`` prefix) that never carries its cause, a deliberate refusal keeps its
status and message, and a success answers with the shape its response model promises. The doubles are in
``tests/_agent_behaviour_doubles.py``; the orchestrator, Redis, the event bus and the subprocess are never real.
"""

from __future__ import annotations

import asyncio
import json
from functools import partial
from unittest.mock import AsyncMock

import aiohttp
import pytest

from api import agent as agent_api
from tests._agent_behaviour_doubles import BASE, CHANNEL, agent_client, install_agent_doubles, spawn
from tests._behaviour_app import LEAK, assert_error_envelope

_error = partial(assert_error_envelope, prefix="AGENT")  # error_code_prefix="AGENT" on every handler covered
_INTERNAL = "An internal error occurred"  # ``InternalError.safe_message``
_NO_ORCHESTRATOR = "Orchestrator not available - application not fully initialized"


@pytest.fixture
def ns(monkeypatch):
    return install_agent_doubles(monkeypatch)


@pytest.fixture
def client(ns):
    return agent_client(ns)


def _goal(client, goal: str = "say hello"):
    return client.post(f"{BASE}/goal", json={"goal": goal})


def _names(ns) -> list:
    return [(channel, name) for channel, name, _data in ns.events]


# ---------------------------------------------------------------------- receive_goal


def test_a_conversational_goal_answers_its_text_and_publishes_to_the_callers_channel(client, ns) -> None:
    response = _goal(client)

    assert (response.status_code, response.json()) == (200, {"message": "hello back"})
    assert _names(ns) == [
        (CHANNEL, "user_message"),
        (CHANNEL, "goal_received"),
        (CHANNEL, "goal_completed"),
    ]
    ns.security.audit_log.assert_called_with(
        "submit_goal", "admin", "success", {"goal": "say hello", "result": "hello back"}
    )
    assert ns.metrics.record_task_execution.call_args.kwargs["status"] == "success"


def test_a_tool_result_is_reported_with_its_output_and_published_as_tool_output(client, ns) -> None:
    ns.orchestrator.execute_goal.return_value = {
        "tool_name": "execute_system_command",
        "tool_args": {"status": "success", "output": "files"},
    }

    body = _goal(client).json()

    assert body == {"message": "Command executed successfully.\nOutput:\nfiles"}
    assert (CHANNEL, "tool_output", {"output": "files"}) in ns.events


def test_a_result_that_is_not_a_dict_is_answered_as_its_text(client, ns) -> None:
    ns.orchestrator.execute_goal.return_value = "plain text"

    assert _goal(client).json() == {"message": "plain text"}


def test_a_goal_without_permission_is_a_403_that_never_reaches_the_orchestrator(client, ns) -> None:
    ns.security.check_permission.return_value = False

    response = _goal(client)

    assert (response.status_code, response.json()) == (403, {"message": "Permission denied to submit goal"})
    ns.orchestrator.execute_goal.assert_not_called()
    assert ns.events == []


def test_a_goal_before_the_orchestrator_exists_is_a_422_with_its_reason(client) -> None:
    client.app.state.orchestrator = None

    response = _goal(client)

    assert (response.status_code, response.json()["detail"]) == (422, _NO_ORCHESTRATOR)


@pytest.mark.parametrize("body", [{}, {"goal": ""}], ids=["missing", "empty"])
def test_a_goal_that_is_missing_or_empty_is_a_422(client, ns, body) -> None:
    assert client.post(f"{BASE}/goal", json=body).status_code == 422
    ns.orchestrator.execute_goal.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "metric"),
    [
        (RuntimeError(LEAK), "error"),
        (asyncio.TimeoutError(LEAK), "timeout"),
        (aiohttp.ClientError(LEAK), "network_error"),
    ],
    ids=["execution", "timeout", "network"],
)
def test_a_failing_orchestrator_is_a_fixed_500_envelope_and_a_metric_that_never_leaks(client, ns, failure, metric):
    ns.orchestrator.execute_goal.side_effect = failure

    response = _goal(client)

    assert _error(response, 500, "server_error", "receive_goal", _INTERNAL)
    assert ns.metrics.record_task_execution.call_args.kwargs["status"] == metric


# ------------------------------------------------------------------ pause and resume

_CONTROLS = [
    ("pause", "pause_agent_api", "pause_agent", "agent_paused", "Agent paused successfully."),
    ("resume", "resume_agent_api", "resume_agent", "agent_resumed", "Agent resumed successfully."),
]
_CONTROL_IDS = [c[0] for c in _CONTROLS]


@pytest.mark.parametrize(("path", "operation", "method", "event", "message"), _CONTROLS, ids=_CONTROL_IDS)
def test_pausing_or_resuming_calls_the_orchestrator_and_broadcasts_the_fixed_state(
    client, ns, path, operation, method, event, message
) -> None:
    response = client.post(f"{BASE}/{path}")

    assert (response.status_code, response.json()) == (200, {"message": message})
    getattr(ns.orchestrator, method).assert_awaited_once_with()
    assert [e[:2] for e in ns.events] == [("global", event)]


@pytest.mark.parametrize(("path", "operation", "method", "event", "message"), _CONTROLS, ids=_CONTROL_IDS)
def test_pausing_or_resuming_without_permission_is_a_403_and_leaves_the_orchestrator_alone(
    client, ns, path, operation, method, event, message
) -> None:
    ns.security.check_permission.return_value = False

    response = client.post(f"{BASE}/{path}")

    assert response.status_code == 403
    assert response.json() == {"message": f"Permission denied to {path} agent."}
    getattr(ns.orchestrator, method).assert_not_called()
    assert ns.events == []


@pytest.mark.parametrize(("path", "operation", "method", "event", "message"), _CONTROLS, ids=_CONTROL_IDS)
def test_pausing_or_resuming_before_the_orchestrator_exists_is_a_422(
    client, path, operation, method, event, message
) -> None:
    client.app.state.orchestrator = None

    response = client.post(f"{BASE}/{path}")

    assert (response.status_code, response.json()["detail"]) == (422, _NO_ORCHESTRATOR)


@pytest.mark.parametrize(("path", "operation", "method", "event", "message"), _CONTROLS, ids=_CONTROL_IDS)
def test_a_failing_pause_or_resume_is_a_fixed_500_envelope_with_a_failure_audit(
    client, ns, path, operation, method, event, message
) -> None:
    getattr(ns.orchestrator, method).side_effect = RuntimeError(LEAK)

    response = client.post(f"{BASE}/{path}")

    assert _error(response, 500, "server_error", operation, _INTERNAL)
    ns.security.audit_log.assert_called_with(f"agent_{path}", "admin", "failure", {"error": "Internal server error"})
    assert ns.events == []


# ---------------------------------------------------------------- command_approval


def _approve(client, approved: bool = True):
    return client.post(f"{BASE}/command_approval", json={"task_id": "t1", "approved": approved})


def test_an_approval_is_published_on_the_tasks_channel_and_echoed(client, ns) -> None:
    response = _approve(client, approved=False)

    assert response.status_code == 200
    assert response.json() == {
        "message": "Approval status received and forwarded.",
        "task_id": "t1",
        "approved": False,
    }
    channel, payload = ns.redis.publish.call_args.args
    assert (channel, json.loads(payload)) == ("command_approval_t1", {"task_id": "t1", "approved": False})


def test_an_approval_without_permission_is_a_403_and_publishes_nothing(client, ns) -> None:
    ns.security.check_permission.return_value = False

    response = _approve(client)

    assert (response.status_code, response.json()) == (403, {"message": "Permission denied to approve/deny commands."})
    ns.redis.publish.assert_not_called()


def test_an_approval_without_a_redis_client_is_a_500_that_says_so(client) -> None:
    client.app.state.main_redis_client = None

    response = _approve(client)

    assert response.status_code == 500
    assert response.json() == {"message": "Redis client not initialized. Cannot process command approval."}


def test_a_failing_publish_is_a_fixed_500_envelope_that_never_leaks(client, ns) -> None:
    ns.redis.publish.side_effect = RuntimeError(LEAK)

    response = _approve(client)

    assert _error(response, 500, "server_error", "command_approval", _INTERNAL)
    ns.security.audit_log.assert_called_with(
        "command_approval", "admin", "failure", {"task_id": "t1", "approved": True, "error": "Internal server error"}
    )


def test_an_approval_missing_its_verdict_is_a_422(client, ns) -> None:
    assert client.post(f"{BASE}/command_approval", json={"task_id": "t1"}).status_code == 422
    ns.redis.publish.assert_not_called()


# ----------------------------------------------------------------- execute_command


def _run(client, command: str = "echo hi"):
    return client.post(f"{BASE}/execute_command", json={"command": command})


def test_a_command_that_succeeds_answers_its_output_and_publishes_start_and_end(client, ns) -> None:
    spawn(ns, stdout=b"hi\n")

    response = _run(client)

    assert response.status_code == 200
    expected = {"message": "Command executed successfully.\nOutput:\nhi", "output": "hi", "status": "success"}
    assert response.json() == expected
    assert _names(ns) == [(CHANNEL, "command_execution_start"), (CHANNEL, "command_execution_end")]
    assert ns.events[-1][2] == {"command": "echo hi", "status": "success", "output": "hi"}


def test_a_command_that_exits_non_zero_is_a_500_with_its_stderr_and_a_failure_audit(client, ns) -> None:
    spawn(ns, stdout=b"o", stderr=b"bad", code=2)

    response = _run(client)

    assert response.status_code == 500
    assert response.json()["status"] == "error"
    assert (response.json()["error"], response.json()["output"]) == ("bad", "o")
    assert ns.events[-1][2]["returncode"] == 2
    assert ns.security.audit_log.call_args.args[:3] == ("execute_command", "admin", "failure")


def test_an_empty_command_is_a_400_and_publishes_an_error_event(client, ns) -> None:
    response = _run(client, "")

    assert (response.status_code, response.json()) == (400, {"message": "No command provided."})
    assert ns.events == [(CHANNEL, "error", {"message": "No command provided for execution."})]


def test_a_command_without_permission_is_a_403_and_never_spawns(client, ns) -> None:
    ns.security.check_permission.return_value = False
    process = spawn(ns)

    response = _run(client)

    assert (response.status_code, response.json()) == (403, {"message": "Permission denied to execute command."})
    process.communicate.assert_not_called()
    assert ns.events == []


def test_a_command_missing_from_the_body_is_a_422(client) -> None:
    assert client.post(f"{BASE}/execute_command", json={}).status_code == 422


def test_a_command_that_cannot_be_started_is_a_fixed_500_envelope_that_never_leaks(client, ns) -> None:
    ns.monkeypatch.setattr(agent_api.asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError(LEAK)))

    response = _run(client)

    assert _error(response, 500, "server_error", "execute_command") == {"operation": "execute_command"}
    assert ns.security.audit_log.call_args.args[3]["reason"] == "subprocess_creation_failed"


def test_a_command_that_times_out_is_killed_and_is_a_fixed_500_envelope(client, ns) -> None:
    process = spawn(ns)
    process.communicate.side_effect = asyncio.TimeoutError()
    process.returncode = None  # still running when the wait gives up: kill_and_reap skips a process that has exited

    response = _run(client)

    assert _error(response, 500, "server_error", "execute_command") == {"operation": "execute_command"}
    # #20924: the shared kill_and_reap (not stubbed) kills the child and waits for it, so no zombie is left
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()
    assert ns.security.audit_log.call_args.args[3]["reason"] == "timeout"
