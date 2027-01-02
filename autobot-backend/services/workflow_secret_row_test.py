# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Storing a workflow secret over a row nobody can use (#22656).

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
from services.workflow_secret_row import ACTION_REPLACED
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
    """One stored row of the name for the workflow: ``live``, ``expired`` or ``deleted``."""
    past = (now_utc() - timedelta(minutes=1)).isoformat() if kind == "expired" else None
    row = store.create_secret(
        _NAME, "api_key", _OLD, scope=WORKFLOW_SCOPE, chat_id=_WORKFLOW, created_by=owner, expires_at=past
    )
    if kind == "deleted":
        assert store.delete_secret(row["id"], deleted_by=owner)
    return row["id"]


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
    app, caller = FastAPI(), SimpleNamespace(user=None)
    app.include_router(routes.router, prefix="/api/workflow-secrets")
    app.dependency_overrides[routes.get_current_user] = lambda: caller.user
    with (
        patch.object(routes, "_svc", return_value=service),
        patch.object(routes, "get_workflow_manager", return_value=manager),
        patch.object(routes, "audit_secret_op", AsyncMock()) as audited,
        TestClient(app) as http,
    ):

        def send(user_id: str, role: str = "user"):
            caller.user = {"user_id": user_id, "username": "a-user-name", "role": role}
            return http.post("/api/workflow-secrets", json={"name": _NAME, "value": _NEW, "workflow_id": _WORKFLOW})

        yield SimpleNamespace(as_user=send, manager=manager, audited=audited)


_UNUSABLE = [
    ("live", None, "no_owner"),
    ("live", "", "no_owner"),
    ("expired", _ALICE, "expired"),
    ("deleted", _ALICE, "deleted"),
    ("expired", _BOB, "expired"),
    ("deleted", _BOB, "deleted"),
]


@pytest.mark.parametrize(("kind", "stored_by", "reason"), _UNUSABLE)
def test_the_workflows_owner_takes_an_unusable_row_over(store, service, post, kind, stored_by, reason) -> None:
    secret_id = _row(store, kind, stored_by)

    response = post.as_user(_ALICE)

    assert response.status_code == 201
    assert _rows(store) == [(secret_id, _ALICE, 1, None)]
    assert service.get_secret_value(_NAME, _ALICE, _WORKFLOW) == _NEW
    replaced = [entry for entry in store.get_audit_log(secret_id) if entry["action"] == ACTION_REPLACED]
    assert [(entry["performed_by"], entry["details"]) for entry in replaced] == [(_ALICE, {"reason": reason})]
    assert post.audited.await_args.kwargs["replaced"] == reason


@pytest.mark.parametrize(("kind", "stored_by", "_reason"), _UNUSABLE)
def test_nothing_of_the_old_value_is_answered_logged_or_recorded(store, post, caplog, kind, stored_by, _reason) -> None:
    _row(store, kind, stored_by)
    with caplog.at_level("DEBUG"):
        answer = post.as_user(_ALICE).text
    assert _OLD not in answer + caplog.text + repr(store.get_audit_log()) + repr(post.audited.await_args_list)


@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize(
    ("kind", "stored_by"), [("live", None), ("live", _ALICE), ("expired", _ALICE), ("deleted", _ALICE)]
)
def test_a_person_who_does_not_own_the_workflow_takes_no_row_over(store, post, role, kind, stored_by) -> None:
    _row(store, kind, stored_by)
    before = _rows(store)
    assert post.as_user(_BOB, role).status_code == 409
    assert _rows(store) == before


def test_another_persons_live_row_is_refused_to_the_workflows_owner(store, service, post) -> None:
    _row(store, "live", _BOB)
    assert post.as_user(_ALICE).status_code == 409
    assert service.get_secret_value(_NAME, _BOB, _WORKFLOW) == _OLD


@pytest.mark.parametrize("owner", [None, ""])
def test_a_workflow_that_records_no_owner_lets_nobody_take_a_row_over(store, post, owner) -> None:
    post.manager.active_workflows[_WORKFLOW].owner_id = owner
    _row(store, "live", owner)
    assert post.as_user(_ALICE).status_code == 409


def test_an_ownerless_row_of_a_workflow_that_is_not_stored_stays(store, post) -> None:
    post.manager.active_workflows.clear()
    _row(store, "live", None)
    before = _rows(store)
    assert post.as_user(_ALICE).status_code == 409
    assert _rows(store) == before


@pytest.mark.parametrize("kind", ["expired", "deleted"])
def test_a_person_replaces_their_own_unusable_row_without_owning_the_workflow(store, service, post, kind) -> None:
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
    ("kind", "workflow_id"), [("no-row", _WORKFLOW), ("deleted", _WORKFLOW), ("no-row", None)], ids=str
)
def test_two_stores_at_once_end_with_one_row_and_one_refusal(store, service, first_held, kind, workflow_id) -> None:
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
    assert len(_rows(store)) == 1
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
