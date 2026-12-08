# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.terminal`` session, command and information routes (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch52`` to ``TestBatch57TerminalMigrations`` (the session,
command, input, signal, history and audit routes) and the information route of ``TestBatch110TerminalCOMPLETE``:
a failing collaborator is a fixed 500 envelope that never carries its cause, a deliberate refusal keeps its status,
and a success answers with the shape its response model promises. The doubles are in
``_terminal_behaviour_doubles.py``; no test reaches Redis, a PTY or a shell.
"""

from __future__ import annotations

from datetime import datetime, timezone
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api import terminal as terminal_api
from api._behaviour_helpers import LEAK, assert_error_envelope
from api._terminal_behaviour_doubles import BASE, USER, break_configs, break_connections, install, terminal_client
from autobot_shared.status_enums import CommandRisk
from constants.error_constants import ERR_SESSION_NOT_FOUND
from constants.terminal_constants import MODERATE_RISK_PATTERNS, RISKY_COMMAND_PATTERNS
from security.session_ownership import build_owner_metadata

_error = partial(assert_error_envelope, prefix="TERMINAL")  # error_code_prefix="TERMINAL" on every handler covered
_SID = "sess-1"


@pytest.fixture
def term(monkeypatch):
    return install(monkeypatch)


@pytest.fixture
def client(term):
    return terminal_client(terminal_api.router)


def _seed(term, *, active: bool = False, sid: str = _SID) -> None:
    term.configs[sid] = {"session_id": sid, "user_id": "u", "security_level": "standard", "created_at": "t"}
    if active:
        term.manager.active_connections[sid] = object()


def _command_boom(ns) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError(LEAK)

    ns.monkeypatch.setattr(terminal_api, "command_assessment_payload", boom)


def _call(method: str, path: str, **kwargs):
    return lambda c: getattr(c, method)(f"{BASE}{path}", **kwargs)


_ENDPOINTS = [
    ("create_terminal_session", _call("post", "/sessions", json={}), break_configs),
    ("list_terminal_sessions", _call("get", "/sessions"), break_configs),
    ("get_terminal_session", _call("get", f"/sessions/{_SID}"), break_configs),
    ("delete_terminal_session", _call("delete", f"/sessions/{_SID}"), break_configs),
    ("execute_single_command", _call("post", "/command", json={"command": "ls"}), _command_boom),
    ("send_terminal_input", _call("post", f"/sessions/{_SID}/input", json={"text": "x"}), break_connections),
    ("send_terminal_signal", _call("post", f"/sessions/{_SID}/signal/SIGINT"), break_connections),
    ("get_terminal_command_history", _call("get", f"/sessions/{_SID}/history"), break_configs),
    ("get_session_audit_log", _call("get", f"/audit/{_SID}"), break_configs),
]


@pytest.mark.parametrize(("operation", "call", "breaker"), _ENDPOINTS, ids=[e[0] for e in _ENDPOINTS])
def test_a_failing_collaborator_is_a_fixed_500_envelope_that_never_leaks(client, term, operation, call, breaker):
    breaker(term)

    response = call(client)

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


# ------------------------------------------------------------------ sessions


def test_creating_a_session_stores_an_owned_config_and_returns_its_websocket_url(client, term) -> None:
    response = client.post(f"{BASE}/sessions", json={"security_level": "elevated", "conversation_id": "c1"})

    body = response.json()
    stored = term.configs[body["session_id"]]
    assert response.status_code == 200
    assert (body["status"], body["security_level"]) == ("created", "elevated")
    assert body["websocket_url"] == f"/api/terminal/ws/{body['session_id']}"
    assert "ssh_keys" not in body
    assert stored["owner"] == build_owner_metadata(USER).get("owner")
    assert stored["conversation_id"] == "c1"


def test_creating_a_session_can_load_ssh_keys_and_a_failure_to_load_them_names_no_cause(client, term) -> None:
    loaded = client.post(f"{BASE}/sessions", json={"setup_ssh_keys": True, "chat_id": "c"}).json()
    term.secrets.setup_ssh_keys.side_effect = RuntimeError(LEAK)
    failed = client.post(f"{BASE}/sessions", json={"setup_ssh_keys": True})

    assert loaded["ssh_keys"] == {"keys_loaded": 2}
    assert failed.status_code == 200
    assert failed.json()["ssh_keys"] == {"error": "Internal server error"}
    assert LEAK not in failed.text


def test_the_session_list_counts_total_and_active(client, term) -> None:
    _seed(term, active=True)
    _seed(term, sid="sess-2")

    body = client.get(f"{BASE}/sessions").json()

    assert (body["total"], body["active"]) == (2, 1)
    assert {s["session_id"]: s["is_active"] for s in body["sessions"]} == {_SID: True, "sess-2": False}


def test_an_unknown_session_is_a_404_on_every_session_route(client) -> None:
    calls = [
        _call("get", "/sessions/nope"),
        _call("delete", "/sessions/nope"),
        _call("get", "/sessions/nope/history"),
        _call("get", "/audit/nope"),
    ]

    for call in calls:
        response = call(client)
        assert (response.status_code, response.json()["detail"]) == (404, ERR_SESSION_NOT_FOUND)


def test_a_known_session_answers_its_config_and_statistics_when_active(client, term) -> None:
    _seed(term, active=True)
    term.manager.session_stats[_SID] = {"messages_sent": 3}

    body = client.get(f"{BASE}/sessions/{_SID}").json()

    assert (body["session_id"], body["is_active"]) == (_SID, True)
    assert body["config"]["security_level"] == "standard"
    assert body["statistics"] == {"messages_sent": 3}


def test_deleting_a_session_closes_its_connection_cleans_its_keys_and_forgets_it(client, term, monkeypatch) -> None:
    _seed(term, active=True)
    close = AsyncMock()
    monkeypatch.setattr(term.manager, "close_connection", close)

    response = client.delete(f"{BASE}/sessions/{_SID}")

    assert (response.status_code, response.json()) == (200, {"session_id": _SID, "status": "deleted"})
    close.assert_awaited_once_with(_SID)
    term.secrets.cleanup_session_keys.assert_awaited_once_with(_SID)
    assert _SID not in term.configs


def test_a_failed_key_cleanup_does_not_keep_the_session_alive_or_leak(client, term) -> None:
    _seed(term)
    term.secrets.cleanup_session_keys.side_effect = RuntimeError(LEAK)

    response = client.delete(f"{BASE}/sessions/{_SID}")

    assert response.status_code == 200
    assert _SID not in term.configs
    assert LEAK not in response.text


# ------------------------------------------------------------------ command, input, signal


@pytest.mark.parametrize(
    ("command", "risk", "confirm"),
    [
        ("echo hello", CommandRisk.SAFE, False),
        (f"{RISKY_COMMAND_PATTERNS[0]} /tmp/x", CommandRisk.DANGEROUS, True),
        (f"{MODERATE_RISK_PATTERNS[0]} whoami", CommandRisk.MODERATE, True),
    ],
)
def test_a_command_is_assessed_and_never_run(client, command, risk, confirm) -> None:
    body = client.post(f"{BASE}/command", json={"command": command}).json()

    assert (body["command"], body["status"], body["requires_confirmation"]) == (command, "assessed", confirm)
    assert body["risk_level"] == terminal_api.command_assessment_payload(command, risk)["risk_level"]


def test_input_to_an_inactive_session_is_a_404(client) -> None:
    response = client.post(f"{BASE}/sessions/{_SID}/input", json={"text": "ls"})

    assert (response.status_code, response.json()["detail"]) == (404, "Session not active")


def test_input_is_sent_and_a_password_is_masked_in_the_answer(client, term, monkeypatch) -> None:
    _seed(term, active=True)
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(term.manager, "send_input", send)

    plain = client.post(f"{BASE}/sessions/{_SID}/input", json={"text": "ls"}).json()
    secret = client.post(f"{BASE}/sessions/{_SID}/input", json={"text": "hunter2", "is_password": True})

    assert (plain["status"], plain["input"]) == ("sent", "ls")
    assert secret.json()["input"] == terminal_api.LOG_MASK
    assert "hunter2" not in secret.text
    send.assert_awaited_with(_SID, "hunter2")


def test_a_session_that_refuses_input_is_a_500_naming_the_failure(client, term, monkeypatch) -> None:
    _seed(term, active=True)
    monkeypatch.setattr(term.manager, "send_input", AsyncMock(return_value=False))

    response = client.post(f"{BASE}/sessions/{_SID}/input", json={"text": "x"})

    assert (response.status_code, response.json()["detail"]) == (500, "Failed to send input")


def test_a_session_that_refuses_a_signal_is_a_500_naming_the_failure(client, term, monkeypatch) -> None:
    _seed(term, active=True)
    monkeypatch.setattr(term.manager, "send_signal", AsyncMock(return_value=False))

    response = client.post(f"{BASE}/sessions/{_SID}/signal/SIGINT")

    assert (response.status_code, response.json()["detail"]) == (500, "Failed to send signal")


def test_a_signal_is_mapped_and_sent_and_an_unknown_one_is_a_400(client, term, monkeypatch) -> None:
    _seed(term, active=True)
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(term.manager, "send_signal", send)

    sent = client.post(f"{BASE}/sessions/{_SID}/signal/SIGTERM")
    unknown = client.post(f"{BASE}/sessions/{_SID}/signal/SIGHUP")
    inactive = client.post(f"{BASE}/sessions/other/signal/SIGINT")

    assert (sent.status_code, sent.json()) == (200, {"session_id": _SID, "signal": "SIGTERM", "status": "sent"})
    assert send.await_args.args == (_SID, terminal_api.signal.SIGTERM)
    assert (unknown.status_code, unknown.json()["detail"]) == (400, "Invalid signal: SIGHUP")
    assert (inactive.status_code, inactive.json()["detail"]) == (404, "Session not active")


# ------------------------------------------------------------------ history, audit, information


def test_the_history_of_an_inactive_session_is_empty_with_a_message(client, term) -> None:
    _seed(term)

    body = client.get(f"{BASE}/sessions/{_SID}/history").json()

    assert (body["is_active"], body["history"]) == (False, [])
    assert "not active" in body["message"]


def test_the_history_of_an_active_session_lists_its_commands(client, term) -> None:
    # The handler did not await the async get_command_history, so any active session was a 500 (#22949).
    _seed(term)
    entry = {"command": "ls", "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc), "risk_level": "low"}
    term.manager.active_connections[_SID] = SimpleNamespace(command_history=[entry])

    response = client.get(f"{BASE}/sessions/{_SID}/history")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["is_active"], body["total_commands"]) == (True, 1)
    assert body["history"] == [{"command": "ls", "timestamp": "2026-01-01T00:00:00+00:00", "risk_level": "low"}]


def test_the_audit_log_reports_whether_logging_is_enabled(client, term) -> None:
    _seed(term)
    term.configs[_SID]["enable_logging"] = True

    body = client.get(f"{BASE}/audit/{_SID}").json()

    assert (body["session_id"], body["audit_available"], body["security_level"]) == (_SID, True, "standard")


def test_the_information_route_names_the_api_its_endpoints_and_every_security_level(client) -> None:
    response = client.get(f"{BASE}/")

    body = response.json()
    assert response.status_code == 200
    assert body["name"] == "Consolidated Terminal API"
    assert set(body["endpoints"]) == {"sessions", "websocket", "websocket_ssh"}
    assert body["security_levels"] == [level.value for level in terminal_api.SecurityLevel]
