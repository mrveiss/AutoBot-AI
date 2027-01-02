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
from services.secrets_audit_store import ACTION_ACCESS_FAILED
from services.secrets_service import SecretsService
from services.workflow_automation import executor
from services.workflow_secret_service import WORKFLOW_SCOPE, SecretNameAmbiguous, WorkflowSecretService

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


def test_a_delete_that_finds_nothing_is_recorded_under_the_caller(secrets, store) -> None:
    assert secrets.delete_secret(_NAME, _CAROL) is False
    failed = [entry for entry in store.get_audit_log() if entry["action"] == ACTION_ACCESS_FAILED]
    assert [entry["performed_by"] for entry in failed] == [_CAROL]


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


@pytest.fixture
def per_workflow(store) -> WorkflowSecretService:
    """Alice stored the name for ``wf-1``, then for ``wf-2``."""
    service = WorkflowSecretService(secrets_service=store)
    service.create_secret(_NAME, "value-1", _ALICE, workflow_id="wf-1")
    service.create_secret(_NAME, "value-2", _ALICE, workflow_id="wf-2")
    return service


def _per_run(service: WorkflowSecretService) -> list[str | None]:
    """What a run of ``wf-1``, of ``wf-2`` and of a third workflow gets."""
    return [service.get_secret_value(_NAME, _ALICE, workflow) for workflow in ("wf-1", "wf-2", "wf-3")]


def test_a_run_uses_its_own_workflows_secret_then_the_one_for_all_workflows(per_workflow) -> None:
    assert _per_run(per_workflow) == ["value-1", "value-2", None]
    assert per_workflow.get_secret_value(_NAME, _ALICE) is None
    per_workflow.create_secret(_NAME, "for-all", _ALICE)
    assert _per_run(per_workflow) == ["value-1", "value-2", "for-all"]


def test_an_empty_workflow_id_stores_the_secret_for_all_workflows(store) -> None:
    service = WorkflowSecretService(secrets_service=store)
    service.create_secret(_NAME, "for-all", _ALICE, workflow_id="")
    assert service.get_secret_value(_NAME, _ALICE, "wf-1") == "for-all"
    with pytest.raises(ValueError):
        service.create_secret(_NAME, "second", _ALICE)


def test_a_command_step_resolves_the_secret_of_the_running_workflow(per_workflow, monkeypatch) -> None:
    monkeypatch.setattr(executor, "get_workflow_secret_service", lambda: per_workflow)
    resolved = [executor._resolve_command_secrets(f"use {_TOKEN}", _ALICE, w)[0] for w in ("wf-2", "wf-3")]
    assert resolved == ["use value-2", f"use {_TOKEN}"]


def test_a_change_by_name_alone_is_refused_when_several_workflows_have_it(per_workflow) -> None:
    with pytest.raises(SecretNameAmbiguous):
        per_workflow.update_secret(_NAME, "changed", _ALICE)
    with pytest.raises(SecretNameAmbiguous):
        per_workflow.delete_secret(_NAME, _ALICE)
    assert _per_run(per_workflow) == ["value-1", "value-2", None]


def test_a_change_with_the_workflow_reaches_that_secret_only(per_workflow) -> None:
    per_workflow.create_secret(_NAME, "for-all", _ALICE)
    assert per_workflow.update_secret(_NAME, "changed", _ALICE, "wf-2") is True
    assert per_workflow.update_secret(_NAME, "changed", _ALICE, "wf-3") is False
    assert _per_run(per_workflow) == ["value-1", "changed", "for-all"]
    assert per_workflow.update_secret(_NAME, "all-changed", _ALICE, "") is True
    assert per_workflow.delete_secret(_NAME, _ALICE, "wf-3") is False
    assert per_workflow.delete_secret(_NAME, _ALICE, "wf-1") is True
    assert _per_run(per_workflow) == ["all-changed", "changed", "all-changed"]


def test_a_name_stored_for_one_workflow_is_changed_without_naming_it(store) -> None:
    service = WorkflowSecretService(secrets_service=store)
    service.create_secret(_NAME, "value-1", _ALICE, workflow_id="wf-1")
    assert service.update_secret(_NAME, "changed", _ALICE) is True
    assert service.get_secret_value(_NAME, _ALICE, "wf-1") == "changed"
    assert service.delete_secret(_NAME, _ALICE) is True
    assert service.get_secret_value(_NAME, _ALICE, "wf-1") is None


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
    """A row written straight to the store."""
    return store.create_secret(_NAME, "api_key", value, scope=WORKFLOW_SCOPE, created_by=owner, **columns)["id"]


def test_a_delete_removes_and_records_every_row_of_the_one_workflow(store) -> None:
    past = (now_utc() - timedelta(minutes=1)).isoformat()
    mine = [
        _store_row(store, "one", _ALICE),
        _store_row(store, "two", _ALICE),
        _store_row(store, "old", _ALICE, expires_at=past),
    ]
    kept = {_store_row(store, "value-b", _BOB), _store_row(store, "old", _ALICE, chat_id="wf-1", expires_at=past)}

    assert WorkflowSecretService(secrets_service=store).delete_secret(_NAME, _ALICE) is True

    assert {row["id"] for row in store.list_secrets(scope=WORKFLOW_SCOPE, include_expired=True)} == kept
    for secret_id in mine:
        assert "deactivated" in [entry["action"] for entry in store.get_audit_log(secret_id)]


def _alices(store) -> list:
    return [r for r in store.list_secrets(scope=WORKFLOW_SCOPE, include_expired=True) if r["created_by"] == _ALICE]


def test_a_delete_of_a_name_that_only_has_expired_entries_needs_the_workflow_when_they_differ(store) -> None:
    past = (now_utc() - timedelta(minutes=1)).isoformat()
    _first, second = (_store_row(store, "old", _ALICE, chat_id=w, expires_at=past) for w in ("wf-1", "wf-2"))
    _store_row(store, "value-b", _BOB, chat_id="wf-3")
    service = WorkflowSecretService(secrets_service=store)

    with pytest.raises(SecretNameAmbiguous) as refused:
        service.delete_secret(_NAME, _ALICE)
    assert refused.value.public_detail.endswith("It is stored for: wf-1, wf-2.")  # Alice's only, all expired
    assert service.delete_secret(_NAME, _ALICE, "wf-1") is True
    assert [row["id"] for row in _alices(store)] == [second]
    assert service.delete_secret(_NAME, _ALICE) is True
    assert _alices(store) == []


def test_a_run_and_an_update_take_the_oldest_of_two_entries_for_one_workflow(store) -> None:
    oldest, newest = _store_row(store, "oldest", _ALICE), _store_row(store, "newest", _ALICE)
    service = WorkflowSecretService(secrets_service=store)

    assert service.get_secret_value(_NAME, _ALICE) == "oldest"
    assert service.update_secret(_NAME, "changed", _ALICE) is True
    values = {
        secret_id: store.get_secret(secret_id=secret_id, include_value=True)["value"] for secret_id in (oldest, newest)
    }
    assert values == {oldest: "changed", newest: "newest"}


def test_an_expired_row_does_not_hide_a_live_one(store) -> None:
    past = (now_utc() - timedelta(minutes=1)).isoformat()
    _store_row(store, "old", _ALICE, chat_id="wf-1", expires_at=past)
    _store_row(store, "live", _ALICE)

    assert WorkflowSecretService(secrets_service=store).get_secret_value(_NAME, _ALICE, "wf-1") == "live"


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


@pytest.mark.parametrize(("method", "body"), [("PUT", {"json": {"value": "changed"}}), ("DELETE", {})])
def test_the_routes_ask_for_the_workflow_when_several_have_the_name(client, secrets, method, body) -> None:
    secrets.create_secret(_NAME, "value-1", _ALICE, workflow_id="wf-1")
    alice, path = client(_ALICE), f"/api/workflow-secrets/{_NAME}"

    refused = alice.request(method, path, **body)
    assert refused.status_code == 409 and "workflow_id" in refused.json()["detail"]
    assert secrets.get_secret_value(_NAME, _ALICE, "wf-1") == "value-1"

    assert alice.request(method, path, params={"workflow_id": "wf-1"}, **body).is_success
    assert _values(secrets) == {_ALICE: "value-a", _BOB: "value-b"}
    left = "changed" if method == "PUT" else "value-a"
    assert secrets.get_secret_value(_NAME, _ALICE, "wf-1") == left


def test_the_list_names_the_workflow_of_each_secret(client, secrets) -> None:
    secrets.create_secret(_NAME, "value-1", _ALICE, workflow_id="wf-1")
    rows = client(_ALICE).get("/api/workflow-secrets").json()
    assert {row["workflow_id"] for row in rows} == {None, "wf-1"}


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
