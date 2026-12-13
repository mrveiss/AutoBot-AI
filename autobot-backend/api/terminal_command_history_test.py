# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``GET /terminal/sessions/{id}/history`` returns an active session's commands (#22949).

The handler called the async ``TerminalManager.get_command_history`` without ``await``, so ``len()`` ran on a
coroutine and every active session's history was a 500. The session store is the real manager with its maps
swapped for test-local ones; the user and admin gates are overridden.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import terminal as terminal_api

_SID = "sess-1"
_USER = {"username": "alice"}


@pytest.fixture
def manager(monkeypatch):
    manager = terminal_api.session_manager
    monkeypatch.setattr(manager, "session_configs", {_SID: {"session_id": _SID, "user_id": "u"}})
    monkeypatch.setattr(manager, "active_connections", {})
    return manager


@pytest.fixture
def client(manager):
    app = FastAPI()
    app.include_router(terminal_api.router, prefix="/api/terminal")
    app.dependency_overrides.update(
        {terminal_api.get_current_user: lambda: _USER, terminal_api.check_admin_permission: lambda: _USER}
    )
    return TestClient(app, raise_server_exceptions=False)


def test_an_active_sessions_history_lists_its_commands(client, manager) -> None:
    entry = {"command": "ls", "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc), "risk_level": "low"}
    manager.active_connections[_SID] = SimpleNamespace(command_history=[entry])

    response = client.get(f"/api/terminal/sessions/{_SID}/history")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["is_active"], body["total_commands"]) == (True, 1)
    assert body["history"] == [{"command": "ls", "timestamp": "2026-01-01T00:00:00+00:00", "risk_level": "low"}]


def test_an_inactive_sessions_history_is_empty(client) -> None:
    body = client.get(f"/api/terminal/sessions/{_SID}/history").json()

    assert (body["is_active"], body["history"]) == (False, [])
