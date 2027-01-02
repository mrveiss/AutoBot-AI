# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The database question routes check the caller's rights (#24576).

The routes run through the router with the real ``check_admin_permission``: the suite's stand-in for
``auth_middleware`` admits everyone, so each test puts the real module in its place and sets only who is signed in.
The secrets store is the real one, in a temporary file.
"""

import importlib
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api
from api import secrets as secrets_api
from services import nl_database_service
from tests.conftest import load_real_auth_middleware

_ADMIN = {"user_id": "alice", "username": "alice", "role": "admin"}
_PERSON = {"user_id": "bob", "username": "bob", "role": "user"}
_DB_URL = "postgresql://localhost/nl_rights_test_db"
_MARKER = "postgresql://someone:" + "x" * 12 + "@db.invalid/app"
_QUESTION = "how many rows are there"

# name -> (method, path, body)
_CALLS = {
    "question_local": ("post", "/query", {"question": _QUESTION}),
    "question_stored": ("post", "/query", {"question": _QUESTION, "db_id": "sales", "db_secret_id": "db-entry"}),
    "schema": ("get", "/schema", None),
    "train": ("post", "/train", {"db_id": "sales", "db_secret_id": "db-entry"}),
    "history": ("get", "/history", None),
}


@pytest.fixture
def store(monkeypatch, tmp_path):
    """A real secrets store in a temporary file; ``get_secret`` is watched."""
    manager = secrets_api.SecretsManager()
    manager._initialized = True
    manager.secrets_file = str(tmp_path / "secrets.json")
    manager.cipher = Fernet(Fernet.generate_key())
    entry = {"owner_id": "alice", "chat_id": None, "encrypted_value": manager._encrypt_value(_DB_URL)}
    manager._save_secrets(
        {
            "db-entry": {**entry, "scope": "general", "type": "database_url"},
            "password-entry": {**entry, "scope": "general", "type": "password"},
            "chat-entry": {**entry, "scope": "chat", "type": "database_url", "chat_id": "c1"},
        }
    )
    monkeypatch.setattr(manager, "get_secret", MagicMock(wraps=manager.get_secret))
    monkeypatch.setattr(secrets_api, "get_secrets_manager", lambda: manager)
    return manager


def _fake_service():
    result = {"question": _QUESTION, "sql": "SELECT 1", "results": [], "columns": []}
    result.update(row_count=0, db_id="local", elapsed_ms=0)
    schema = {"vanna_available": False, "trained_databases": {}, "local_db_path": "data.db"}
    return SimpleNamespace(
        query=AsyncMock(return_value=result),
        get_schema_info=AsyncMock(return_value=schema),
        train_on_external_db=AsyncMock(return_value={"success": True, "db_id": "sales"}),
        get_query_history=AsyncMock(return_value=[]),
    )


@pytest.fixture
def world(monkeypatch, store):
    """The router behind the real gate. ``world.user`` is who is signed in; ``world.service`` answers."""
    # Imported before the swap: a first import while the real module is in place would stay bound to it.
    importlib.import_module("services.mcp_admin_access")
    monkeypatch.setattr("auth_rbac.audit_role_denied", MagicMock())
    original = importlib.import_module("api.nl_database")
    monkeypatch.setattr(api, "nl_database", original)  # restored after, like the sys.modules entry
    real = load_real_auth_middleware()
    monkeypatch.setitem(sys.modules, "auth_middleware", real)
    monkeypatch.delitem(sys.modules, "api.nl_database")
    route = importlib.import_module("api.nl_database")
    state = SimpleNamespace(user=None, service=_fake_service(), store=store)
    monkeypatch.setattr(real, "resolve_human_user", AsyncMock(side_effect=lambda _request: state.user))
    monkeypatch.setattr(real, "admit_opted_in_service", AsyncMock(return_value=None))
    monkeypatch.setattr(route, "get_nl_database_service", lambda: state.service)
    app = FastAPI()
    app.include_router(route.router, prefix="/nl-database")
    state.client = TestClient(app, raise_server_exceptions=False)
    state.route = route
    return state


def _call(world, name):
    method, path, body = _CALLS[name]
    return world.client.request(method, f"/nl-database{path}", json=body)


def _service_was_not_called(world) -> None:
    for method in vars(world.service).values():
        method.assert_not_awaited()
    world.store.get_secret.assert_not_called()


@pytest.mark.parametrize("name", list(_CALLS))
def test_a_caller_who_is_not_signed_in_gets_401(world, name) -> None:
    assert _call(world, name).status_code == 401
    _service_was_not_called(world)


@pytest.mark.parametrize("name", list(_CALLS))
def test_an_ordinary_person_gets_403(world, name) -> None:
    world.user = _PERSON
    assert _call(world, name).status_code == 403
    _service_was_not_called(world)


@pytest.mark.parametrize("name", list(_CALLS))
def test_an_administrator_is_served(world, name) -> None:
    world.user = _ADMIN
    assert _call(world, name).status_code == 200


def test_history_and_questions_use_the_signed_in_id(world) -> None:
    world.user = _ADMIN
    _call(world, "history")
    _call(world, "question_local")
    world.service.get_query_history.assert_awaited_once_with(user_id="alice", limit=50)
    assert world.service.query.await_args.kwargs["user_id"] == "alice"


@pytest.mark.parametrize("name", ["question_stored", "train"])
def test_stored_entry_checks(world, name) -> None:
    world.user = _ADMIN
    method, path, body = _CALLS[name]
    answers = []
    for entry in ("no-such-entry", "password-entry", "chat-entry"):
        response = world.client.request(method, f"/nl-database{path}", json={**body, "db_secret_id": entry})
        answers.append((response.status_code, response.json()))
    assert answers[0] == answers[1] == answers[2]
    assert answers[0][0] == 400
    assert answers[0][1]["detail"]["code"] == world.route.DB_ENTRY_REFUSED_CODE
    world.service.query.assert_not_awaited()
    world.service.train_on_external_db.assert_not_awaited()


@pytest.fixture
def real_service(world, monkeypatch):
    """The real service with no model and no database behind it, and its log watched."""
    service = nl_database_service.NLDatabaseService()
    service._initialized = True
    service._trained_schemas["local"] = "CREATE TABLE kept (id INTEGER)"
    monkeypatch.setattr(service, "_generate_sql", AsyncMock(return_value="SELECT 1"))
    monkeypatch.setattr(service, "_execute_query", AsyncMock(side_effect=RuntimeError(_MARKER)))
    monkeypatch.setattr(service, "_fetch_external_schema", AsyncMock(side_effect=RuntimeError(_MARKER)))
    monkeypatch.setattr(nl_database_service, "logger", MagicMock())
    world.service = service
    world.user = _ADMIN
    return service


@pytest.mark.parametrize(
    "name, code, sentence",
    [
        ("question_stored", "NL_QUERY_FAILED_CODE", nl_database_service._QUERY_FAILED),
        ("train", "NL_TRAIN_FAILED_CODE", nl_database_service._SCHEMA_FAILED),
    ],
)
def test_failure_response_shape(world, real_service, name, code, sentence) -> None:
    response = _call(world, name)
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": getattr(world.route, code), "message": sentence}}
    logged = str(nl_database_service.logger.method_calls)
    assert "RuntimeError" in logged
    assert _MARKER not in logged


def test_training_input_check(world, real_service) -> None:
    body = {"db_id": "local", "db_secret_id": "db-entry"}
    response = world.client.post("/nl-database/train", json=body)
    assert response.status_code == 400
    assert real_service._trained_schemas == {"local": "CREATE TABLE kept (id INTEGER)"}
    real_service._fetch_external_schema.assert_not_awaited()


def test_an_operating_system_error_from_the_store_is_a_server_error(world) -> None:
    world.user = _ADMIN
    world.store.get_secret.side_effect = PermissionError(13, "denied")
    assert _call(world, "question_stored").status_code == 500
    world.service.query.assert_not_awaited()


class _PostgresError(Exception):
    sqlstate = "42P01"


class _MySQLError(Exception):
    __module__ = "pymysql.err"


def _sqlite_error() -> Exception:
    try:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("SELECT * FROM missing_table")
    except sqlite3.OperationalError as exc:
        return exc
    raise AssertionError("the statement was expected to fail")


@pytest.mark.parametrize(
    "error, code",
    [
        (_PostgresError(_MARKER), "42P01"),
        (_MySQLError(1146, _MARKER), "1146"),
        (_sqlite_error(), "SQLITE_ERROR"),
    ],
    ids=["postgresql", "mysql", "sqlite"],
)
def test_the_log_holds_the_drivers_code(world, real_service, error, code) -> None:
    real_service._execute_query.side_effect = error
    _call(world, "question_stored")
    logged = str(nl_database_service.logger.error.call_args)
    assert code in logged
    assert _MARKER not in logged
    assert "missing_table" not in logged


async def test_an_unsupported_scheme_error_does_not_quote_the_address() -> None:
    with pytest.raises(ValueError) as caught:
        await nl_database_service._run_external_query("ab://" + "x" * 12 + "@h/app", "SELECT 1")
    assert "@h/app" not in str(caught.value)
    assert "x" * 12 not in str(caught.value)
