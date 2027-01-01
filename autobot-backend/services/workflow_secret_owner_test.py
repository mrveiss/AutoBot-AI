# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A workflow secret is used and changed only by the person who stored it (#22627).

The real ``SecretsService`` on a throwaway database, under the real workflow-secret service, its routes and the
executor's own resolver.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import workflow_secrets as routes
from autobot_shared.time_utils import now_utc
from services.secrets_service import SecretsService
from services.workflow_automation import executor
from services.workflow_secret_service import WORKFLOW_SCOPE, WorkflowSecretService

_NAME = "DEPLOY_TOKEN"
_ALICE, _BOB, _CAROL = "id-alice", "id-bob", "id-carol"
_TOKEN = f"${{secrets.{_NAME}}}"


@pytest.fixture
def store(tmp_path) -> SecretsService:
    return SecretsService(db_path=str(tmp_path / "secrets.db"), encryption_key=Fernet.generate_key().decode())


@pytest.fixture
def secrets(store) -> WorkflowSecretService:
    """Alice and Bob each stored a secret of the same name."""
    service = WorkflowSecretService(secrets_service=store)
    service.create_secret(_NAME, "value-a", _ALICE)
    service.create_secret(_NAME, "value-b", _BOB)
    return service


def _values(service: WorkflowSecretService) -> dict[str, str | None]:
    return {owner: service.get_secret_value(_NAME, owner) for owner in (_ALICE, _BOB)}


def test_each_person_reads_the_secret_they_stored(secrets) -> None:
    assert _values(secrets) == {_ALICE: "value-a", _BOB: "value-b"}
    assert secrets.get_secret_value(_NAME, _CAROL) is None


@pytest.mark.parametrize(("owner", "other"), [(_ALICE, _BOB), (_BOB, _ALICE)])
def test_an_update_changes_only_the_callers_secret(secrets, owner, other) -> None:
    before = _values(secrets)
    assert secrets.update_secret(_NAME, "changed", owner) is True
    assert _values(secrets) == {owner: "changed", other: before[other]}


@pytest.mark.parametrize(("owner", "other"), [(_ALICE, _BOB), (_BOB, _ALICE)])
def test_a_delete_removes_only_the_callers_secret(secrets, owner, other) -> None:
    before = _values(secrets)
    assert secrets.delete_secret(_NAME, owner) is True
    assert _values(secrets) == {owner: None, other: before[other]}


def test_a_person_with_no_such_secret_changes_nothing(secrets) -> None:
    before = _values(secrets)
    assert secrets.update_secret(_NAME, "changed", _CAROL) is False
    assert secrets.delete_secret(_NAME, _CAROL) is False
    assert _values(secrets) == before


@pytest.mark.parametrize("stored_as", [None, ""])
def test_a_row_without_an_owner_is_nobodys(store, stored_as) -> None:
    store.create_secret(_NAME, "api_key", "value", scope=WORKFLOW_SCOPE, created_by=stored_as)
    service = WorkflowSecretService(secrets_service=store)
    assert [service.get_secret_value(_NAME, owner) for owner in ("", _ALICE)] == [None, None]
    assert service.list_secrets("") == []


def test_an_expired_secret_is_not_used(store) -> None:
    past = (now_utc() - timedelta(minutes=1)).isoformat()
    store.create_secret(_NAME, "api_key", "value", scope=WORKFLOW_SCOPE, created_by=_ALICE, expires_at=past)
    assert WorkflowSecretService(secrets_service=store).get_secret_value(_NAME, _ALICE) is None


def test_a_secret_stored_for_one_workflow_is_found_by_its_name(store) -> None:
    service = WorkflowSecretService(secrets_service=store)
    service.create_secret(_NAME, "value-a", _ALICE, workflow_id="wf-1")
    assert service.get_secret_value(_NAME, _ALICE) == "value-a"


@pytest.mark.parametrize(
    ("owner", "command"), [(_ALICE, "use value-a"), (_BOB, "use value-b"), (_CAROL, f"use {_TOKEN}")]
)
def test_a_run_resolves_only_its_owners_secret(secrets, monkeypatch, owner, command) -> None:
    monkeypatch.setattr(executor, "get_workflow_secret_service", lambda: secrets)
    resolved, injected = executor._resolve_command_secrets(f"use {_TOKEN}", owner)
    assert resolved == command and bool(injected) is (owner != _CAROL)


def test_a_reference_left_in_place_is_logged_with_the_count_and_the_workflow_only(secrets, monkeypatch, caplog) -> None:
    monkeypatch.setattr(executor, "get_workflow_secret_service", lambda: secrets)
    with caplog.at_level("WARNING"):
        executor._resolve_command_secrets(f"use {_TOKEN} and ${{secrets.OTHER}}", _CAROL, "wf-7")
    lines = [record.getMessage() for record in caplog.records if "left in place" in record.getMessage()]
    assert len(lines) == 1 and "wf-7" in lines[0] and "2 secret reference(s)" in lines[0]
    assert not [text for text in (_NAME, "OTHER", _ALICE, _BOB, _CAROL) if text in lines[0]]


def test_the_same_owner_cannot_store_a_name_twice(secrets) -> None:
    with pytest.raises(ValueError):
        secrets.create_secret(_NAME, "second", _ALICE)
    assert _values(secrets) == {_ALICE: "value-a", _BOB: "value-b"}


def _store_row(store, value: str, owner: str, **columns) -> str:
    """A row written straight to the store, as one saved before the duplicate-name rule."""
    return store.create_secret(_NAME, "api_key", value, scope=WORKFLOW_SCOPE, created_by=owner, **columns)["id"]


def test_a_delete_removes_and_records_every_row_of_the_callers_name(store) -> None:
    past = (now_utc() - timedelta(minutes=1)).isoformat()
    mine = [
        _store_row(store, "one", _ALICE),
        _store_row(store, "two", _ALICE),
        _store_row(store, "old", _ALICE, chat_id="wf-1", expires_at=past),
    ]
    theirs = _store_row(store, "value-b", _BOB)

    assert WorkflowSecretService(secrets_service=store).delete_secret(_NAME, _ALICE) is True

    assert [row["id"] for row in store.list_secrets(scope=WORKFLOW_SCOPE, include_expired=True)] == [theirs]
    for secret_id in mine:
        assert "deactivated" in [entry["action"] for entry in store.get_audit_log(secret_id)]


def test_an_expired_row_does_not_hide_a_live_one(store) -> None:
    past = (now_utc() - timedelta(minutes=1)).isoformat()
    _store_row(store, "old", _ALICE, chat_id="wf-1", expires_at=past)
    _store_row(store, "live", _ALICE, chat_id="wf-2")

    assert WorkflowSecretService(secrets_service=store).get_secret_value(_NAME, _ALICE) == "live"


def test_an_expired_secret_does_not_block_a_new_one(store) -> None:
    past = (now_utc() - timedelta(minutes=1)).isoformat()
    _store_row(store, "old", _ALICE, expires_at=past)
    service = WorkflowSecretService(secrets_service=store)

    service.create_secret(_NAME, "new", _ALICE)

    assert service.get_secret_value(_NAME, _ALICE) == "new"


# --- through the routes ---------------------------------------------------------


@pytest.fixture
def client(secrets):
    """The real routes as whoever ``as_user`` names; the audit trail has its own test."""
    app, caller = FastAPI(), SimpleNamespace(user=None)
    app.include_router(routes.router, prefix="/api/workflow-secrets")
    app.dependency_overrides[routes.get_current_user] = lambda: caller.user
    with (
        patch.object(routes, "_svc", return_value=secrets),
        patch.object(routes, "audit_secret_op", AsyncMock()),
        TestClient(app) as http,
    ):

        def as_user(user_id: str, role: str = "user") -> TestClient:
            caller.user = {"user_id": user_id, "sub": "a-user-name", "username": "a-user-name", "role": role}
            return http

        yield as_user


def test_the_update_route_changes_only_the_callers_secret(client, secrets) -> None:
    response = client(_BOB).put(f"/api/workflow-secrets/{_NAME}", json={"value": "changed"})
    assert response.status_code == 200
    assert _values(secrets) == {_ALICE: "value-a", _BOB: "changed"}


def test_the_delete_route_removes_only_the_callers_secret(client, secrets) -> None:
    assert client(_BOB).delete(f"/api/workflow-secrets/{_NAME}").status_code == 204
    assert _values(secrets) == {_ALICE: "value-a", _BOB: None}


@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize(("method", "body"), [("PUT", {"json": {"value": "changed"}}), ("DELETE", {})])
def test_a_name_the_caller_did_not_store_answers_as_an_unknown_name(client, secrets, role, method, body) -> None:
    before = _values(secrets)
    theirs = client(_CAROL, role).request(method, f"/api/workflow-secrets/{_NAME}", **body)
    unknown = client(_CAROL, role).request(method, "/api/workflow-secrets/NO_SUCH_NAME", **body)
    assert theirs.status_code == unknown.status_code == 404
    assert theirs.json() == unknown.json()
    assert _values(secrets) == before


def test_a_second_person_may_store_the_same_name(client, secrets) -> None:
    created = client(_CAROL).post("/api/workflow-secrets", json={"name": _NAME, "value": "value-c"})
    assert created.status_code == 201
    assert secrets.get_secret_value(_NAME, _CAROL) == "value-c"
    assert _values(secrets) == {_ALICE: "value-a", _BOB: "value-b"}


def test_a_second_secret_of_the_callers_name_is_a_409(client, secrets) -> None:
    response = client(_ALICE).post("/api/workflow-secrets", json={"name": _NAME, "value": "second"})
    assert response.status_code == 409
    assert secrets.get_secret_value(_NAME, _ALICE) == "value-a"
