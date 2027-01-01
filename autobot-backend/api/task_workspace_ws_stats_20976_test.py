# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#20976: ``GET /api/workspace/stats`` lists the manager's workspaces, to an administrator only.

The REAL ``check_admin_permission`` answers through a ``TestClient``; the identity it reads and the manager are
stood in. The removal route the page also calls is checked for the same refusals.
"""

from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.docker_task_workspace import WorkspaceInfo
from services.docker_workspace_removal import WorkspaceRemovalError, WorkspaceVolumeMissingError
from tests.conftest import load_real_auth_middleware

_ROUTES = {"stats": ("GET", "/api/workspace/stats"), "remove": ("DELETE", "/api/workspace/tasks/task-7")}
_INFO = WorkspaceInfo(
    task_id="task-7",
    container_id="c-7",
    volume_name="v-7",
    image="alpine:3.18",
    created_at=1.0,
    last_active=2.0,
    checkpoint_tags=["one"],
)


@pytest.fixture
def client(monkeypatch):
    """A client whose gate is the production code; ``identity.user`` is the human it resolves."""
    real = load_real_auth_middleware()
    monkeypatch.setitem(sys.modules, "auth_middleware", real)
    monkeypatch.delitem(sys.modules, "api.task_workspace_ws", raising=False)
    routes = importlib.import_module("api.task_workspace_ws")
    identity = SimpleNamespace(user=None)
    monkeypatch.setattr(real, "resolve_human_user", AsyncMock(side_effect=lambda _request: identity.user))
    manager = SimpleNamespace(list_all=AsyncMock(return_value=[_INFO]), destroy=AsyncMock())
    monkeypatch.setattr(routes, "get_task_workspace_manager", AsyncMock(return_value=manager))
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    yield TestClient(app, raise_server_exceptions=False), identity, manager
    sys.modules.pop("api.task_workspace_ws", None)


def _person(role: str) -> dict:
    return {"username": role, "role": role, "user_id": "u-20976", "id": "u-20976", "auth_method": "jwt"}


def test_an_admin_gets_the_managers_list_and_limits(client) -> None:
    test_client, identity, _ = client
    identity.user = _person("admin")

    body = test_client.get(_ROUTES["stats"][1]).json()

    assert body["active_count"] == 1
    assert body["workspaces"] == [vars(_INFO)]
    assert isinstance(body["disk_quota_enabled"], bool)


@pytest.mark.parametrize(("method", "path"), _ROUTES.values(), ids=list(_ROUTES))
@pytest.mark.parametrize(("role", "status"), [(None, 401), ("user", 403)], ids=["anonymous", "non-admin"])
def test_a_caller_who_is_not_an_admin_is_refused(client, role, status: int, method: str, path: str) -> None:
    test_client, identity, manager = client
    identity.user = _person(role) if role else None

    assert test_client.request(method, path).status_code == status
    manager.list_all.assert_not_awaited()
    manager.destroy.assert_not_awaited()


def test_a_removal_docker_refused_is_503_without_dockers_text(client) -> None:
    test_client, identity, manager = client
    identity.user = _person("admin")
    error = WorkspaceRemovalError("volume v-7 was not removed")
    error.__cause__ = RuntimeError("daemon-says-volume-in-use")
    manager.destroy.side_effect = error

    reply = test_client.delete(_ROUTES["remove"][1])

    assert reply.status_code == 503
    assert "daemon-says" not in reply.text and "v-7" not in reply.text


def test_a_resume_whose_volume_is_gone_is_409(client) -> None:
    test_client, identity, manager = client
    identity.user = _person("admin")
    manager.create = AsyncMock(side_effect=WorkspaceVolumeMissingError("volume v-7 is gone"))

    reply = test_client.post("/api/workspace/tasks/task-7/create")

    assert reply.status_code == 409
    assert "v-7" not in reply.text
