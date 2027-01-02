# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Administrators see which workflow secrets are stored, without values, and deactivate one by id (#22627).

The real routes, admin gate, service and store; the signed-in person and the audit writes are stood in for.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import workflow_secrets as routes
from autobot_shared.time_utils import now_utc
from services.secrets_service import SecretsService
from services.workflow_secret_row import SET_ASIDE_PREFIX
from services.workflow_secret_service import WORKFLOW_SCOPE, WorkflowSecretService

_PATH = "/api/workflow-secrets/admin"
_VALUE = "value-no-administrator-reads"  # nosec B105  # test fixture
_ALICE = "id-alice"


@pytest.fixture
def store(tmp_path) -> SecretsService:
    return SecretsService(db_path=str(tmp_path / "secrets.db"), encryption_key=Fernet.generate_key().decode())


@pytest.fixture
def ids(store) -> dict[str, str]:
    """A live, an expired, a deleted and an ownerless workflow secret, and one entry of another scope."""
    past = (now_utc() - timedelta(minutes=1)).isoformat()

    def _add(name: str, scope: str = WORKFLOW_SCOPE, owner: str | None = _ALICE, **columns) -> str:
        return store.create_secret(name, "api_key", _VALUE, scope=scope, created_by=owner, **columns)["id"]

    made = {
        "live": _add("LIVE", chat_id="wf-1"),
        "expired": _add("EXPIRED", expires_at=past),
        "deleted": _add("DELETED"),
        "ownerless": _add("OWNERLESS", owner=None),
        "general": _add("GENERAL", scope="general"),
    }
    assert store.delete_secret(made["deleted"], deleted_by=_ALICE)
    return made


def _is_active(store: SecretsService, secret_id: str) -> int:
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute("SELECT is_active FROM secrets WHERE id = ?", (secret_id,)).fetchone()[0]
    finally:
        conn.close()


@pytest.fixture
def client(store):
    """The routes as whoever ``as_role`` names; ``None`` is nobody signed in."""
    app, caller = FastAPI(), SimpleNamespace(user=None)
    app.include_router(routes.router, prefix="/api/workflow-secrets")
    app.dependency_overrides[routes.get_current_user] = lambda: caller.user
    with (
        patch.object(routes, "_svc", return_value=WorkflowSecretService(secrets_service=store)),
        patch.object(routes, "audit_secret_op", AsyncMock()) as audited,
        patch("auth_middleware.admit_opted_in_service", AsyncMock(return_value=None)),
        patch("services.mcp_admin_access.admin_gate_caller", AsyncMock(side_effect=lambda *_args: caller.user)),
        patch("auth_rbac.audit_role_denied", MagicMock()),
        TestClient(app) as http,
    ):

        def as_role(role: str | None) -> TestClient:
            caller.user = {"user_id": "id-admin", "username": "a-user-name", "role": role} if role else None
            return http

        yield SimpleNamespace(as_role=as_role, audited=audited)


def test_an_administrator_sees_every_workflow_secret_and_no_value(client, ids) -> None:
    response = client.as_role("admin").get(_PATH)

    assert response.status_code == 200
    seen = {row["id"]: (row["name"], row["owner_id"], row["active"], row["expired"]) for row in response.json()}
    assert seen == {
        ids["live"]: ("LIVE", _ALICE, True, False),
        ids["expired"]: ("EXPIRED", _ALICE, True, True),
        ids["deleted"]: ("DELETED", _ALICE, False, False),
        ids["ownerless"]: ("OWNERLESS", None, True, False),
    }
    assert {row["id"]: row["workflow_id"] for row in response.json()}[ids["live"]] == "wf-1"
    assert _VALUE not in response.text and "value" not in response.json()[0]


def test_the_list_is_audited_with_the_administrator_and_a_count_only(client, ids) -> None:
    assert client.as_role("admin").get(_PATH).status_code == 200

    (call,) = client.audited.await_args_list
    assert call.args[:2] == ("LIST", None)
    assert call.kwargs == {"actor": "id-admin", "count": 4}


def test_a_row_set_aside_is_listed_under_its_set_aside_name(client, store, ids) -> None:
    past = (now_utc() - timedelta(minutes=1)).isoformat()
    old_id = store.create_secret(
        "AGAIN", "api_key", _VALUE, scope=WORKFLOW_SCOPE, chat_id="wf-1", created_by=_ALICE, expires_at=past
    )["id"]
    WorkflowSecretService(secrets_service=store).create_secret("AGAIN", "new", _ALICE, workflow_id="wf-1")

    rows = {row["id"]: row for row in client.as_role("admin").get(_PATH).json()}

    old = rows[old_id]
    assert (old["name"], old["owner_id"], old["active"], old["expired"]) == (
        f"{SET_ASIDE_PREFIX}{old_id}",
        _ALICE,
        True,
        True,
    )


def test_an_administrator_deactivates_one_by_id_and_the_row_stays(client, store, ids) -> None:
    response = client.as_role("admin").post(f"{_PATH}/{ids['ownerless']}/deactivate")

    assert response.status_code == 204
    assert _is_active(store, ids["ownerless"]) == 0
    assert _is_active(store, ids["live"]) == 1
    records = [(call.args[0], call.args[1], call.args[3]) for call in client.audited.await_args_list]
    assert records == [("DELETE", ids["ownerless"], "attempted"), ("DELETE", ids["ownerless"], "success")]
    assert {call.kwargs["actor"] for call in client.audited.await_args_list} == {"id-admin"}


def test_an_entry_of_another_scope_is_not_deactivated_here(client, store, ids) -> None:
    assert client.as_role("admin").post(f"{_PATH}/{ids['general']}/deactivate").status_code == 404
    assert _is_active(store, ids["general"]) == 1


@pytest.mark.parametrize(("role", "status_code"), [("user", 403), (None, 401)])
def test_only_an_administrator_reaches_either_route(client, store, ids, role, status_code) -> None:
    http = client.as_role(role)
    assert http.get(_PATH).status_code == status_code
    assert http.post(f"{_PATH}/{ids['live']}/deactivate").status_code == status_code
    assert _is_active(store, ids["live"]) == 1
    client.audited.assert_not_awaited()
