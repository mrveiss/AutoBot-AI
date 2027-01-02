# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Storing a workflow secret under a name a deleted or expired row holds (#22656).

The real store on a throwaway database, under the real service and routes; the workflow is a real one in a stand-in
for the manager's two dictionaries.
"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import workflow_secrets as routes
from autobot_shared.time_utils import now_utc
from services import workflow_secret_row
from services.secrets_service import SecretsService
from services.workflow_automation.models import ActiveWorkflow
from services.workflow_secret_row import ACTION_SET_ASIDE, SET_ASIDE_PREFIX, SecretNameHeld
from services.workflow_secret_service import WORKFLOW_SCOPE, WorkflowSecretService

_NAME = "DEPLOY_TOKEN"
_WORKFLOW = "wf-1"
_ALICE, _BOB = "id-alice", "id-bob"  # Alice owns the workflow
_OLD, _NEW = "the-value-before", "the-value-after"


@pytest.fixture
def store(tmp_path) -> SecretsService:
    return SecretsService(db_path=str(tmp_path / "secrets.db"), encryption_key=Fernet.generate_key().decode())


@pytest.fixture
def service(store) -> WorkflowSecretService:
    return WorkflowSecretService(secrets_service=store)


def _row(store: SecretsService, kind: str, owner: str | None) -> str:
    """One stored row of the name for the workflow: ``live``, ``expired`` or ``deleted``, every column filled."""
    past = (now_utc() - timedelta(minutes=1)).isoformat() if kind == "expired" else None
    row = store.create_secret(
        _NAME,
        "token",
        _OLD,
        scope=WORKFLOW_SCOPE,
        chat_id=_WORKFLOW,
        description="the old one",
        metadata={"kept": "yes"},
        created_by=owner,
        expires_at=past,
    )
    if kind == "deleted":
        assert store.delete_secret(row["id"], deleted_by=owner)
    conn = sqlite3.connect(store.db_path)
    try:
        with conn:
            conn.execute(
                "UPDATE secrets SET access_count = 3, last_accessed_at = created_at WHERE id = ?", (row["id"],)
            )
    finally:
        conn.close()
    return row["id"]


def _stored(store: SecretsService) -> dict[str, dict]:
    """Every column of every row in the table, by row id."""
    conn = sqlite3.connect(store.db_path)
    try:
        conn.row_factory = sqlite3.Row
        return {row["id"]: dict(row) for row in conn.execute("SELECT * FROM secrets").fetchall()}
    finally:
        conn.close()


def _set_aside(row: dict) -> dict:
    """What the row reads as once set aside: its name alone differs."""
    return {**row, "name": f"{SET_ASIDE_PREFIX}{row['id']}"}


def _rows(store: SecretsService) -> list[tuple]:
    """``(id, created_by, is_active, expires_at)`` of every row in the table."""
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute("SELECT id, created_by, is_active, expires_at FROM secrets").fetchall()
    finally:
        conn.close()


@pytest.fixture
def post(service):
    """POST the name for the workflow as one person; the audit trail's own writes are stood in for."""
    workflow = ActiveWorkflow(
        workflow_id=_WORKFLOW, name="n", description="d", session_id="s", steps=[], owner_id=_ALICE
    )
    manager = SimpleNamespace(active_workflows={_WORKFLOW: workflow}, completed_workflows={})
    app, caller, built = FastAPI(), SimpleNamespace(user=None), SimpleNamespace(manager=manager)
    app.include_router(routes.router, prefix="/api/workflow-secrets")
    app.dependency_overrides[routes.get_current_user] = lambda: caller.user
    with (
        patch.object(routes, "_svc", return_value=service),
        patch.object(routes, "get_workflow_manager", SimpleNamespace(peek=lambda: built.manager)),
        patch.object(routes, "recorded_workflow_owner", AsyncMock(return_value=None)) as recorded,
        patch.object(routes, "audit_secret_op", AsyncMock()) as audited,
        TestClient(app) as http,
    ):

        def send(user_id: str, role: str = "user"):
            caller.user = {"user_id": user_id, "username": "a-user-name", "role": role}
            return http.post("/api/workflow-secrets", json={"name": _NAME, "value": _NEW, "workflow_id": _WORKFLOW})

        yield SimpleNamespace(as_user=send, manager=manager, audited=audited, built=built, recorded=recorded)


_UNUSABLE = [
    ("expired", None, "expired"),
    ("deleted", None, "deleted"),
    ("expired", _ALICE, "expired"),
    ("deleted", _ALICE, "deleted"),
    ("expired", _BOB, "expired"),
    ("deleted", _BOB, "deleted"),
]


@pytest.mark.parametrize(("kind", "stored_by", "reason"), _UNUSABLE)
def test_a_deleted_or_expired_row_keeps_every_column_but_its_name(
    store, service, post, kind, stored_by, reason
) -> None:
    old_id = _row(store, kind, stored_by)
    before = _stored(store)[old_id]

    assert post.as_user(_ALICE).status_code == 201

    rows = _stored(store)
    assert rows.pop(old_id) == _set_aside(before)
    assert [(row["name"], row["created_by"], row["is_active"], row["expires_at"]) for row in rows.values()] == [
        (_NAME, _ALICE, 1, None)
    ]
    assert service.get_secret_value(_NAME, _ALICE, _WORKFLOW) == _NEW
    entries = [entry for entry in store.get_audit_log(old_id) if entry["action"] == ACTION_SET_ASIDE]
    assert [(entry["performed_by"], entry["details"]) for entry in entries] == [
        (_ALICE, {"reason": reason, "name": _NAME})
    ]
    assert post.audited.await_args.kwargs["set_aside_id"] == old_id
    post.recorded.assert_not_awaited()  # this worker holds the workflow


@pytest.mark.parametrize(("kind", "stored_by", "_reason"), _UNUSABLE)
def test_nothing_of_the_old_value_is_answered_logged_or_recorded(store, post, caplog, kind, stored_by, _reason) -> None:
    _row(store, kind, stored_by)
    with caplog.at_level("DEBUG"):
        answer = post.as_user(_ALICE).text
    assert _OLD not in answer + caplog.text + repr(store.get_audit_log()) + repr(post.audited.await_args_list)


@pytest.mark.parametrize("owner", [None, ""])
def test_an_active_row_without_an_owner_is_refused_and_unchanged(store, post, owner) -> None:
    old_id = _row(store, "live", owner)
    before = _stored(store)

    response = post.as_user(_ALICE)

    assert response.status_code == 409
    assert SecretNameHeld.public_detail in response.text
    assert _stored(store) == before
    assert [entry for entry in store.get_audit_log(old_id) if entry["action"] == ACTION_SET_ASIDE] == []
    assert post.audited.await_args.args[3] == "denied"


def test_a_name_set_aside_twice_leaves_two_old_rows_and_one_active(store, service) -> None:
    ids = []
    for value in ("first", "second"):
        ids.append(service.create_secret(_NAME, value, _ALICE, workflow_id=_WORKFLOW)["id"])
        assert service.delete_secret(_NAME, _ALICE, _WORKFLOW)
    third = service.create_secret(_NAME, "third", _ALICE, workflow_id=_WORKFLOW)["id"]

    rows = _stored(store)

    assert {row_id: (row["name"], row["is_active"]) for row_id, row in rows.items()} == {
        ids[0]: (f"{SET_ASIDE_PREFIX}{ids[0]}", 0),
        ids[1]: (f"{SET_ASIDE_PREFIX}{ids[1]}", 0),
        third: (_NAME, 1),
    }
    assert service.get_secret_value(_NAME, _ALICE, _WORKFLOW) == "third"
    with pytest.raises(ValueError):  # no API accepts the name of a row set aside
        routes._validate_secret_name(rows[ids[0]]["name"])
    with pytest.raises(ValueError):
        routes.WorkflowSecretCreateRequest(name=rows[ids[0]]["name"], value=_NEW)


def test_an_expired_row_set_aside_does_not_come_back_under_its_name(store, service) -> None:
    old_id = _row(store, "expired", _ALICE)
    service.create_secret(_NAME, _NEW, _ALICE, workflow_id=_WORKFLOW)
    aside = _stored(store)[old_id]

    assert service.delete_secret(_NAME, _ALICE, _WORKFLOW)

    assert _stored(store)[old_id] == aside
    assert service.get_secret_value(_NAME, _ALICE, _WORKFLOW) is None
    assert service.list_secrets(_ALICE) == []


def test_a_store_that_sets_nothing_aside_records_no_such_row(store, post) -> None:
    assert post.as_user(_ALICE).status_code == 201
    assert "set_aside_id" not in post.audited.await_args.kwargs


def _held_elsewhere(post, how: str) -> None:
    """This worker does not hold the workflow: it has no manager, or its manager does not know the id."""
    if how == "no-manager":
        post.built.manager = None
    else:
        post.manager.active_workflows.clear()


@pytest.mark.parametrize("how", ["no-manager", "unknown-id"])
def test_the_recorded_owner_of_a_workflow_held_elsewhere_sets_a_row_aside(store, post, how) -> None:
    _held_elsewhere(post, how)
    post.recorded.return_value = _ALICE
    old_id = _row(store, "deleted", _BOB)
    before = _stored(store)[old_id]

    assert post.as_user(_ALICE).status_code == 201

    assert _stored(store)[old_id] == _set_aside(before)
    post.recorded.assert_awaited_once_with(_WORKFLOW)


@pytest.mark.parametrize("recorded", [_ALICE, "", None])
def test_another_person_is_refused_for_a_workflow_held_elsewhere(store, post, recorded) -> None:
    _held_elsewhere(post, "unknown-id")
    post.recorded.return_value = recorded
    _row(store, "deleted", _ALICE)
    before = _stored(store)
    assert post.as_user(_BOB).status_code == 409
    assert _stored(store) == before


def test_an_unreadable_owner_record_is_nobody_and_no_server_error(store, post) -> None:
    _held_elsewhere(post, "no-manager")
    post.recorded.side_effect = ConnectionError("unreachable")
    _row(store, "deleted", _BOB)
    before = _stored(store)
    assert post.as_user(_ALICE).status_code == 409
    assert _stored(store) == before


@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize(
    ("kind", "stored_by"), [("live", None), ("live", _ALICE), ("expired", _ALICE), ("deleted", _ALICE)]
)
def test_a_person_who_does_not_own_the_workflow_changes_no_row(store, post, role, kind, stored_by) -> None:
    _row(store, kind, stored_by)
    before = _stored(store)
    assert post.as_user(_BOB, role).status_code == 409
    assert _stored(store) == before


def test_another_persons_live_row_is_refused_to_the_workflows_owner(store, service, post) -> None:
    _row(store, "live", _BOB)
    assert post.as_user(_ALICE).status_code == 409
    assert service.get_secret_value(_NAME, _BOB, _WORKFLOW) == _OLD


@pytest.mark.parametrize("owner", [None, ""])
def test_a_workflow_that_records_no_owner_lets_nobody_else_set_a_row_aside(store, post, owner) -> None:
    post.manager.active_workflows[_WORKFLOW].owner_id = owner
    _row(store, "deleted", _BOB)
    before = _stored(store)
    assert post.as_user(_ALICE).status_code == 409
    assert _stored(store) == before


def test_a_workflow_that_is_not_stored_lets_nobody_else_set_a_row_aside(store, post) -> None:
    post.manager.active_workflows.clear()
    _row(store, "deleted", None)
    before = _stored(store)
    assert post.as_user(_ALICE).status_code == 409
    assert _stored(store) == before


@pytest.mark.parametrize("kind", ["expired", "deleted"])
def test_a_person_stores_over_their_own_unusable_row_without_owning_the_workflow(store, service, post, kind) -> None:
    _row(store, kind, _BOB)
    assert post.as_user(_BOB).status_code == 201
    assert service.get_secret_value(_NAME, _BOB, _WORKFLOW) == _NEW


def test_a_deleted_secret_can_be_stored_again(service) -> None:
    service.create_secret(_NAME, _OLD, _ALICE, workflow_id=_WORKFLOW)
    assert service.delete_secret(_NAME, _ALICE)
    service.create_secret(_NAME, _NEW, _ALICE, workflow_id=_WORKFLOW)
    assert service.get_secret_value(_NAME, _ALICE, _WORKFLOW) == _NEW


@pytest.fixture
def first_held(monkeypatch) -> Event:
    """The first store is held after it has read the rows, until the second has read them too or half a second passed.

    The event is set once the first store has read. With the write lock the second cannot read before the first ends.
    """
    real_read, first_has_read, second_has_read = workflow_secret_row._rows_of_name, Event(), Event()

    def _read(cursor, new):
        rows = real_read(cursor, new)
        if first_has_read.is_set():
            second_has_read.set()
        else:
            first_has_read.set()
            second_has_read.wait(timeout=0.5)
        return rows

    monkeypatch.setattr(workflow_secret_row, "_rows_of_name", _read)
    return first_has_read


@pytest.mark.parametrize(
    ("kind", "workflow_id"),
    [("no-row", _WORKFLOW), ("deleted", _WORKFLOW), ("expired", _WORKFLOW), ("no-row", None)],
    ids=str,
)
def test_two_stores_at_once_end_with_one_usable_row_and_one_refusal(
    store, service, first_held, kind, workflow_id
) -> None:
    if kind != "no-row":
        _row(store, kind, _ALICE)

    def _store(value: str) -> str:
        try:
            service.create_secret(_NAME, value, _ALICE, workflow_id=workflow_id, workflow_owner_id=_ALICE)
        except ValueError:
            return "refused"
        return value

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_store, "first")
        assert first_held.wait(timeout=10)
        second = pool.submit(_store, "second")
        ended = [first.result(timeout=30), second.result(timeout=30)]

    assert ended == ["first", "refused"]
    rows = _stored(store).values()
    assert len(rows) == (1 if kind == "no-row" else 2)
    usable = [row["name"] for row in rows if row["is_active"] and row["expires_at"] is None]
    assert usable == [_NAME]
    assert service.get_secret_value(_NAME, _ALICE, _WORKFLOW) == "first"


def test_only_the_recorded_owners_row_is_used_or_changed(store, service, monkeypatch) -> None:
    secret_id = _row(store, "live", _BOB)
    looked_up = {"id": secret_id, "name": _NAME, "chat_id": _WORKFLOW, "created_by": _ALICE}
    with monkeypatch.context() as patched:
        patched.setattr(service, "_mine", lambda *_args, **_kwargs: [looked_up])
        assert service.get_secret_value(_NAME, _ALICE, _WORKFLOW) is None
        assert service.update_secret(_NAME, _NEW, _ALICE) is False
        assert service.delete_secret(_NAME, _ALICE) is False
    assert _rows(store) == [(secret_id, _BOB, 1, None)]
    assert service.get_secret_value(_NAME, _BOB, _WORKFLOW) == _OLD
