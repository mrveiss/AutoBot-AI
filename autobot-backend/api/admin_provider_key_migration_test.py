# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The provider-key migration proposal: admin only, pending until a human decides, moves nothing (#22614 AC4)."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.admin_provider_key_migration as route
from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from testkit.canonical_gate import canonical_resolver, real_admin_gate
from testkit.fake_async_session import FakeAsyncSession

_ADMIN = {"username": "admin", "role": "admin", "user_id": "admin-1"}
_URL = "/api/admin/provider-keys"
_VALUE = "env-secret-value-22614"  # pragma: allowlist secret


async def _noop(*_args, **_kwargs):
    return None


def _client(session=None) -> TestClient:
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_db_session] = lambda: session or FakeAsyncSession(assign_ids=uuid.uuid4)
    return TestClient(app)


def _as_admin():
    auth = MagicMock()
    auth.get_user_from_request.return_value = _ADMIN
    return canonical_resolver("auth_rbac.resolve_human_user", auth)


@pytest.fixture
def env_key(monkeypatch):
    """One provider key in the environment, none in the vault."""
    monkeypatch.setenv("VIRUSTOTAL_API_KEY", _VALUE)
    monkeypatch.setattr("services.provider_key_migration_action._find_system_secret_id", AsyncMock(return_value=None))
    monkeypatch.setattr("services.provider_key_migration_action.env_key_names", lambda: ["VIRUSTOTAL_API_KEY"])


@pytest.fixture
def audited(monkeypatch):
    rows = []

    async def _audit_log(operation, **kwargs):
        rows.append((operation, kwargs))
        return True

    monkeypatch.setattr(ApprovalGateService, "_notify", lambda self, event, approval: _noop())
    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", _audit_log)
    return rows


def test_a_non_admin_is_refused_on_both_routes(env_key):
    auth = MagicMock()
    auth.get_user_from_request.return_value = {"username": "u2", "role": "user", "user_id": "u2"}
    with real_admin_gate(auth) as wire:
        client = wire(_client())
        assert client.get(f"{_URL}/env-keys").status_code in (401, 403)
        assert client.post(f"{_URL}/migration-requests").status_code in (401, 403)


def test_the_listing_names_the_env_held_keys_and_never_a_value(env_key):
    with _as_admin():
        response = _client().get(f"{_URL}/env-keys")
    assert response.json() == {"names": ["VIRUSTOTAL_API_KEY"]}
    assert _VALUE not in response.text


def test_no_proposal_when_nothing_is_held_only_in_the_environment(monkeypatch, audited):
    monkeypatch.setattr("services.provider_key_migration_action.env_key_names", lambda: [])
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    with _as_admin():
        response = _client(session).post(f"{_URL}/migration-requests")
    assert response.status_code == 409
    assert not [o for o in session.added if isinstance(o, Approval)] and audited == []


def test_a_proposal_is_one_pending_request_audited_before_it_exists_and_carries_no_value(env_key, audited):
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    with _as_admin():
        response = _client(session).post(f"{_URL}/migration-requests")

    assert response.status_code == 201, response.text
    approvals = [o for o in session.added if isinstance(o, Approval)]
    assert len(approvals) == 1
    approval = approvals[0]
    assert approval.status == "pending" and approval.approval_type == "destructive_action"
    assert approval.context["action"] == "provider_key_env_migration"
    assert approval.context["names"] == ["VIRUSTOTAL_API_KEY"]
    assert [op for op, _ in audited] == ["provider_key.env_migration_proposed"]
    assert audited[0][1]["details"] == {"approval_id": str(approval.id)}
    assert _VALUE not in repr(approval.context) + approval.description + response.text


def test_the_response_names_the_keys_of_the_returned_pending_proposal_not_todays_scan(env_key, audited, monkeypatch):
    older = Approval(
        id=uuid.uuid4(),
        status="pending",
        context={"action": "provider_key_env_migration", "scope": "all", "names": ["OLDER_NAME"]},
    )

    async def _existing(*_args, **_kwargs):
        return older

    monkeypatch.setattr(route, "create_proposal_once", _existing)
    with _as_admin():
        response = _client().post(f"{_URL}/migration-requests")

    assert response.status_code == 201, response.text
    assert response.json()["names"] == ["OLDER_NAME"]  # today's scan says VIRUSTOTAL_API_KEY
