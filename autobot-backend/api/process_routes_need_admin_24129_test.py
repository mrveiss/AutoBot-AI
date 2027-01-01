# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The process routes answer only an administrator (#24129).

The REAL admin gate answers here (under pytest ``auth_middleware`` is a stub that admits everyone); only the
identity it reads is stood in. The log socket's own check is covered with every other socket (#14965).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import process_management
from testkit.canonical_gate import no_user_middleware, real_admin_gate

_REQUESTS = {
    "spawn_process": ("POST", "/api/processes/spawn", {"agent_id": "a", "command": "true"}),
    "get_process_status": ("GET", "/api/processes/p1", None),
    "get_process_logs": ("GET", "/api/processes/p1/logs", None),
    "send_process_signal": ("POST", "/api/processes/p1/signal", {"signal": "SIGTERM"}),
    "list_agent_processes": ("GET", "/api/agents/a/processes", None),
}


def _person(role: str) -> dict:
    return {"username": role, "role": role, "user_id": "u-24129", "id": "u-24129", "auth_method": "session"}


@pytest.fixture
def service(monkeypatch) -> MagicMock:
    stand_in = MagicMock(
        spawn_process=AsyncMock(return_value="p1"),
        get_process_status=AsyncMock(return_value={"status": "completed", "log_excerpt": "text"}),
        signal_process=AsyncMock(return_value=True),
        get_agent_processes=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(process_management, "_process_svc", stand_in)
    return stand_in


def _ask_as(user, name: str) -> int:
    method, path, body = _REQUESTS[name]
    middleware = no_user_middleware()
    middleware.get_user_from_request.return_value = user
    app = FastAPI()
    app.include_router(process_management.router, prefix="/api")
    with real_admin_gate(middleware) as wire:
        return wire(TestClient(app)).request(method, path, json=body).status_code


def test_the_requests_cover_every_http_route_of_the_file() -> None:
    assert len([r for r in process_management.router.routes if getattr(r, "methods", None)]) == len(_REQUESTS)


@pytest.mark.parametrize("name", sorted(_REQUESTS))
@pytest.mark.parametrize(("user", "answer"), [(None, 401), (_person("user"), 403)], ids=["nobody", "not an admin"])
def test_a_caller_who_is_no_administrator_is_refused(service, name: str, user, answer: int) -> None:
    assert _ask_as(user, name) == answer
    assert service.method_calls == []


@pytest.mark.parametrize("name", sorted(_REQUESTS))
def test_an_administrator_is_served(service, name: str) -> None:
    assert _ask_as(_person("admin"), name) == 200
    assert len(service.method_calls) == 1
