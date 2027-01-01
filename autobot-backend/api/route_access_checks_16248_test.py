# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Who the task memory, cache, chat reset and NPU health routes are for (#16248).

Every request here runs the REAL gates (``testkit.canonical_gate``); only the identity they read is faked. The
handlers' services are doubles, so a refused request is one that never reached them. Chat creation is covered in
``chat_sessions_put_test.py``.
"""

import contextlib
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.cache_management as cache_management
import api.chat_sessions as chat_sessions
import api.npu_workers as npu_workers
import api.task_memory as task_memory
import api.task_memory_cleanup_audit as cleanup_audit
import auth_service_opt_in
import security.human_admin as human_admin
from testkit.canonical_gate import no_user_middleware, real_admin_gate
from tests.helpers._audit_double import AuditDouble, unwritable_attempt

_GATES = ("check_admin_permission", "get_current_user")
_CLEANUP = "task_memory.cleanup"

#: (method, route path, request path, body, for administrators only)
_TASK_ROUTES = [
    ("get", "/statistics", "/statistics", None, True),
    ("get", "/tasks/history", "/tasks/history", None, True),
    ("post", "/tasks", "/tasks", {"task_name": "n", "description": "d"}, False),
    ("put", "/tasks/{task_id}", "/tasks/t1", {"status": "completed"}, True),
    (
        "post",
        "/tasks/{task_id}/markdown-reference",
        "/tasks/t1/markdown-reference",
        {"task_id": "t1", "markdown_file_path": "a.md"},
        False,
    ),
    ("get", "/markdown/scan", "/markdown/scan", None, True),
    ("get", "/markdown/search", "/markdown/search?query=ab", None, False),
    ("get", "/markdown/{file_path:path}/references", "/markdown/a.md/references", None, False),
    ("get", "/embeddings/cache-stats", "/embeddings/cache-stats", None, False),
    ("delete", "/cleanup", "/cleanup", None, True),
    ("get", "/active-tasks", "/active-tasks", None, True),
]
_CONFIG = {"defaultTTLMinutes": 5, "settingsTTLMinutes": 10, "autoCleanupEnabled": True, "maxCacheSizeMB": 100}


def _signed_in(role: str):
    middleware = no_user_middleware()
    user = {"username": f"a-{role}", "user_id": f"u-{role}", "role": role}
    middleware.get_user_from_request.return_value = user
    return middleware


_CALLERS = {"anonymous": no_user_middleware, "user": lambda: _signed_in("user"), "admin": lambda: _signed_in("admin")}


@contextlib.contextmanager
def _client(module, caller: str):
    app = FastAPI()
    app.include_router(module.router)
    with real_admin_gate(_CALLERS[caller](), gates=_GATES) as wire:
        yield wire(TestClient(app, raise_server_exceptions=False))


def _expected_refusal(caller: str, admin_only: bool) -> int | None:
    if caller == "anonymous":
        return 401
    return 403 if caller == "user" and admin_only else None


@pytest.fixture
def services(monkeypatch):
    """The two ways into the task memory handlers; each one stops the handler as soon as it is reached."""
    managers = AsyncMock(side_effect=RuntimeError("reached"))
    tracker = MagicMock(side_effect=RuntimeError("reached"))
    monkeypatch.setattr(task_memory, "_get_managers", managers)
    monkeypatch.setattr(task_memory, "get_task_tracker", tracker)
    return managers, tracker


def test_every_task_memory_route_has_a_case():
    routes = {(method.lower(), r.path) for r in task_memory.router.routes for method in r.methods}
    assert routes == {(method, path) for method, path, *_ in _TASK_ROUTES}


@pytest.mark.parametrize("caller", list(_CALLERS))
@pytest.mark.parametrize("method,_route,path,body,admin_only", _TASK_ROUTES)
def test_task_memory_route_access(services, method, _route, path, body, admin_only, caller):
    with _client(task_memory, caller) as client:
        response = client.request(method.upper(), path, json=body)

    refusal = _expected_refusal(caller, admin_only)
    reached = any(service.called for service in services)
    if refusal:
        assert (response.status_code, reached) == (refusal, False), response.text
    else:
        assert response.status_code not in (401, 403) and reached, response.text


@pytest.fixture
def records(monkeypatch):
    """The memory manager behind the cleanup, with the audit actor named."""
    manager = MagicMock()
    manager.cleanup_old_data.return_value = {"tasks_deleted": 3, "embeddings_deleted": 0}
    monkeypatch.setattr(task_memory, "_get_managers", AsyncMock(return_value=(manager, MagicMock())))
    monkeypatch.setattr(cleanup_audit, "request_actor", AsyncMock(return_value="admin-1"))
    return manager


def _cleanup(caller: str, audit: AuditDouble, **kwargs):
    with audit.patch(), _client(task_memory, caller) as client:
        return client.delete("/cleanup?days_to_keep=45", **kwargs)


@pytest.mark.parametrize("caller,code", [("anonymous", 401), ("user", 403)])
def test_a_refused_cleanup_deletes_nothing(records, caller, code):
    audit = AuditDouble()
    assert _cleanup(caller, audit).status_code == code
    records.cleanup_old_data.assert_not_called()
    assert [e for e in audit.events if e.action == _CLEANUP] == []


def test_an_admin_cleanup_is_on_the_audit_trail(records):
    audit = AuditDouble()
    response = _cleanup("admin", audit)

    assert response.status_code == 200, response.text
    assert response.json()["cleanup_results"] == {"tasks_deleted": 3, "embeddings_deleted": 0}
    records.cleanup_old_data.assert_called_once_with(45)
    attempted, done = [e for e in audit.events if e.action == _CLEANUP]
    assert (attempted.outcome, done.outcome) == ("attempted", "success")
    assert done.metadata["attempt_id"] == attempted.id and done.actor_id == "admin-1"
    assert done.metadata["details"] == {"days_to_keep": 45, "memory_entries_deleted": 3}
    assert done.resource_id == "memory_entries"


def test_a_cleanup_that_cannot_be_recorded_deletes_nothing(records):
    assert _cleanup("admin", AuditDouble(written=unwritable_attempt)).status_code == 503
    records.cleanup_old_data.assert_not_called()


def test_the_cleanup_is_not_for_the_internal_service_key(records, monkeypatch):
    monkeypatch.setattr(human_admin.auth_middleware, "verify_internal_api_key", lambda key: key == "svc-key")
    response = _cleanup("admin", AuditDouble(), headers={"X-Internal-API-Key": "svc-key"})

    assert response.status_code == 403, response.text
    records.cleanup_old_data.assert_not_called()


@pytest.fixture
def cache(monkeypatch):
    """The cache routes' reads and writes, as doubles."""
    doubles = {
        "load_config": MagicMock(return_value=None),
        "save_config": MagicMock(),
        "redis_databases": MagicMock(return_value={}),
        "backend_caches_status": MagicMock(return_value={}),
    }
    for name, double in doubles.items():
        monkeypatch.setattr(cache_management, name, double)
    return doubles


@pytest.mark.parametrize("caller", list(_CALLERS))
@pytest.mark.parametrize(
    "method,path,body,service,admin_only",
    [
        ("GET", "/stats", None, "redis_databases", False),
        ("GET", "/config", None, "load_config", True),
        ("POST", "/config", _CONFIG, "save_config", True),
    ],
)
def test_cache_route_access(cache, method, path, body, service, admin_only, caller):
    with _client(cache_management, caller) as client:
        response = client.request(method, path, json=body)

    refusal = _expected_refusal(caller, admin_only)
    assert response.status_code == (refusal or 200), response.text
    assert cache[service].called is (refusal is None)


@pytest.mark.parametrize(
    "method,path,body,service,with_key",
    [
        ("GET", "/stats", None, "redis_databases", 200),
        ("GET", "/config", None, "load_config", 200),
        ("POST", "/config", _CONFIG, "save_config", 401),
    ],
)
def test_the_service_key_reads_the_cache_and_cannot_save(cache, monkeypatch, method, path, body, service, with_key):
    """The SLM proxy's key, with no user the backend can verify."""
    monkeypatch.setattr(auth_service_opt_in, "verify_internal_api_key", lambda key: key == "svc-key")
    audit = AuditDouble()
    with audit.patch(), _client(cache_management, "anonymous") as client:
        assert client.request(method, path, json=body).status_code == 401
        assert not cache[service].called
        response = client.request(method, path, json=body, headers={"X-Internal-API-Key": "svc-key"})

    assert response.status_code == with_key, response.text
    assert cache[service].called is (with_key == 200)
    admitted = [e.actor_id for e in audit.events]
    assert admitted == (["service:slm-cache-proxy"] if with_key == 200 else [])


@pytest.mark.parametrize("caller", list(_CALLERS))
def test_npu_health_is_for_signed_in_users(monkeypatch, caller):
    probe = AsyncMock(side_effect=RuntimeError("reached"))
    monkeypatch.setattr(npu_workers, "assert_egress_policy", probe)
    with _client(npu_workers, caller) as client:
        response = client.get("/npu/health")

    if caller == "anonymous":
        assert (response.status_code, probe.await_count) == (401, 0), response.text
    else:
        assert (response.status_code, probe.await_count) == (502, 1), response.text


@pytest.mark.parametrize("caller", list(_CALLERS))
def test_chat_reset_is_for_signed_in_users(monkeypatch, caller):
    event = MagicMock()
    monkeypatch.setattr(chat_sessions, "log_chat_event", event)
    monkeypatch.setattr(chat_sessions, "get_chat_history_manager", MagicMock())
    with _client(chat_sessions, caller) as client:
        response = client.post("/chat/reset")

    refused = caller == "anonymous"
    assert response.status_code == (401 if refused else 200), response.text
    assert event.called is not refused
