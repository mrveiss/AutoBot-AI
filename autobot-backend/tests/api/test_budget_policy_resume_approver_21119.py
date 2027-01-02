# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The resume route records the verified calling admin as approver, not a literal (#21119), and resumes the agent
with the same control as the heartbeat route (#8734)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.budget_policies as bp
import auth_middleware as _stub_auth
from models.heartbeat import AgentRuntimeState, HeartbeatStatus
from testkit.fake_async_session import FakeAsyncSession, FakeResult
from tests.helpers._audit_double import AuditDouble

_URL = "/api/budget-policies/a1/resume"


@pytest.fixture
def client(real_auth_middleware, monkeypatch):
    identity = SimpleNamespace(user=None)
    audit = AuditDouble()
    agent = AgentRuntimeState(
        id=uuid.uuid4(),
        agent_id="a1",
        status=HeartbeatStatus.PAUSED.value,
        paused_by="alice",
        heartbeat_interval_seconds=60,
    )
    scheduler = MagicMock(enable_agent=AsyncMock())

    async def _no_token(_request):
        return None

    middleware = SimpleNamespace(
        get_user_from_request=lambda _request: identity.user,
        _extract_user_from_run_jwt=_no_token,
        _extract_user_from_device_jwt=_no_token,
    )
    monkeypatch.setattr(real_auth_middleware, "get_auth_middleware", lambda: middleware)

    monkeypatch.setattr("services.audit.audit.record_committed", audit.record)
    app = FastAPI()
    app.include_router(bp.router, prefix="/api")
    app.dependency_overrides[_stub_auth.check_admin_permission] = real_auth_middleware.check_admin_permission
    app.dependency_overrides[bp.get_current_user] = real_auth_middleware.get_current_user
    app.dependency_overrides[bp.get_db_session] = lambda: FakeAsyncSession(default_result=FakeResult([agent]))
    app.dependency_overrides[bp._get_scheduler] = lambda: scheduler
    return SimpleNamespace(http=TestClient(app), identity=identity, audit=audit, agent=agent, scheduler=scheduler)


def _actors(client) -> set:
    return {(event.resource_id, event.actor_id) for event in client.audit.events}


def test_resume_records_calling_admin_id(client) -> None:
    client.identity.user = {"id": "u-42", "username": "alice", "role": "admin"}
    answer = client.http.post(_URL, json={"approved_by": "mallory"})
    assert (answer.status_code, answer.json()["success"]) == (200, True)
    assert _actors(client) == {("a1", "u-42")}
    assert (client.agent.status, client.agent.paused_by) == (HeartbeatStatus.ACTIVE.value, None)
    client.scheduler.enable_agent.assert_awaited_once_with("a1", 60)


def test_an_agent_that_is_not_paused_is_left_alone(client) -> None:
    client.identity.user = {"id": "u-42", "username": "alice", "role": "admin"}
    client.agent.status = HeartbeatStatus.TERMINATED.value
    answer = client.http.post(_URL)
    assert (answer.status_code, answer.json()["success"]) == (200, False)
    assert client.agent.status == HeartbeatStatus.TERMINATED.value
    assert client.audit.events == []


def test_resume_refuses_a_caller_with_no_principal_id_and_records_nothing(client) -> None:
    """#21368: a username-only admin is not an identity; no ``or "unknown"`` approver is stored."""
    client.identity.user = {"username": "root", "role": "admin"}
    assert client.http.post(_URL).status_code == 401
    assert client.audit.events == []
    assert client.agent.status == HeartbeatStatus.PAUSED.value


def test_resume_records_an_admitted_service_by_its_service_name(client) -> None:
    client.identity.user = {"username": "service:slm", "role": "admin", "service": True}
    assert client.http.post(_URL).status_code == 200
    assert _actors(client) == {("a1", "service:slm")}


def test_resume_never_records_placeholder(client) -> None:
    client.identity.user = {"sub": "sub-7", "username": "bob", "role": "admin"}
    client.http.post(_URL)
    assert client.audit.events[0].actor_id not in ("admin", "system", "")
