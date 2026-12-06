# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The field-seal re-key proposal: admin only, pending until a human decides, rewrites nothing (#20744)."""

import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.admin_field_reseal as route
from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from autobot_shared.secrets_envelope import PREVIOUS_ROOT_KEY_ENV
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from testkit.canonical_gate import canonical_resolver, real_admin_gate
from testkit.fake_async_session import FakeAsyncSession
from testkit.root_key import fresh_root_key

_ADMIN = {"username": "admin", "role": "admin", "user_id": "admin-1"}
_URL = "/api/admin/field-seal"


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
def audited(monkeypatch):
    rows = []

    async def _audit_log(operation, **kwargs):
        rows.append((operation, kwargs))
        return True

    monkeypatch.setattr(ApprovalGateService, "_notify", lambda self, event, approval: _noop())
    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", _audit_log)
    return rows


def test_a_non_admin_is_refused_on_both_routes(monkeypatch):
    monkeypatch.setenv(PREVIOUS_ROOT_KEY_ENV, fresh_root_key())
    auth = MagicMock()
    auth.get_user_from_request.return_value = {"username": "u2", "role": "user", "user_id": "u2"}
    with real_admin_gate(auth) as wire:
        client = wire(_client())
        assert client.get(f"{_URL}/sites").status_code in (401, 403)
        assert client.post(f"{_URL}/reseal-requests").status_code in (401, 403)


def test_the_site_list_names_every_site_and_whether_the_previous_key_is_set(monkeypatch):
    monkeypatch.delenv(PREVIOUS_ROOT_KEY_ENV, raising=False)
    with _as_admin():
        body = _client().get(f"{_URL}/sites").json()
    assert body["previous_root_key_configured"] is False
    assert {"company_pm_config", "telegram_bot_token", "whatsapp_app_secret"} <= {s["name"] for s in body["sites"]}


def test_no_proposal_without_the_previous_root_key(monkeypatch, audited):
    monkeypatch.delenv(PREVIOUS_ROOT_KEY_ENV, raising=False)
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    with _as_admin():
        response = _client(session).post(f"{_URL}/reseal-requests")
    assert response.status_code == 409
    assert not [o for o in session.added if isinstance(o, Approval)] and audited == []


def test_a_proposal_is_one_pending_bulk_request_audited_before_it_exists(monkeypatch, audited):
    monkeypatch.setenv(PREVIOUS_ROOT_KEY_ENV, fresh_root_key())
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    with _as_admin():
        response = _client(session).post(f"{_URL}/reseal-requests")

    assert response.status_code == 201, response.text
    approvals = [o for o in session.added if isinstance(o, Approval)]
    assert len(approvals) == 1, "one bulk proposal, not one per site"
    approval = approvals[0]
    assert approval.status == "pending" and approval.approval_type == "destructive_action"
    assert approval.context["action"] == "field_seal_reseal"
    assert len(approval.context["sites"]) == len(response.json()["sites"]) >= 6
    assert [op for op, _ in audited] == ["field_seal.reseal_proposed"]
    assert audited[0][1]["details"] == {"approval_id": str(approval.id)}
