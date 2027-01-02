# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#19510, #22312: every lookup of a Secrets host takes the caller and the chat; a deleted host is recorded.

Driven through the routes, over a real secrets file store in a temporary directory.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import api.infrastructure as infrastructure_api
import api.secrets as secrets_api
from api import user_ssh_hosts, vnc_host_target, vnc_manager, vnc_proxy
from api.schemas_system import ChatSecretScope, SecretCreateRequest
from api.secrets_audit_store_18648_test import SECRET_ID
from api.secrets_defects_20557_test import _manager
from api.user_ssh_hosts import VNC_COMPANION_HOST_KEY
from api.vnc_host_target_22145_test import SECRETS_HOST, VIEWER, _entry, _store_holds
from api.vnc_rfb_client import VncFrame
from services.audit.audit import AuditAction
from testkit.fresh_secrets_manager import fresh_secrets_manager  # noqa: F401 -- autouse

_ADMIN = {"user_id": "user-42", "username": "admin", "role": "admin"}
_NON_ADMIN = {"user_id": "user-7", "username": "viewer", "role": "user"}
_HOST_METADATA = {"host": "box.example.test", "username": "alice", "vnc_port": 5905, "capabilities": ["ssh", "vnc"]}


def _add(manager, name: str, secret_type: str, chat_id: str | None = None, **metadata) -> str:
    scope = ChatSecretScope.CHAT if chat_id else ChatSecretScope.GENERAL
    request = SecretCreateRequest(
        name=name, type=secret_type, scope=scope, chat_id=chat_id, value=f"{name}-value", metadata=metadata
    )
    return manager.create_secret(request).id


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A real store: one general host and one host of chat ``chat-a``, each with its VNC password."""
    manager = _manager(tmp_path)
    monkeypatch.setattr(secrets_api, "get_secrets_manager", lambda: manager)
    general = _add(manager, "general-box", "infrastructure_host", **_HOST_METADATA)
    chat_host = _add(manager, "chat-box", "infrastructure_host", "chat-a", **_HOST_METADATA)
    _add(manager, "general-vnc", "password", vnc_host_id=general)
    _add(manager, "chat-vnc", "password", "chat-a", vnc_host_id=chat_host)
    manager.general, manager.chat_host = general, chat_host
    return manager


@pytest.fixture
def identity():
    return dict(_ADMIN)


@pytest.fixture
def client(identity):
    app = FastAPI()
    app.include_router(infrastructure_api.router, prefix="/api/infrastructure")
    app.include_router(secrets_api.router, prefix="/api/secrets")
    app.include_router(vnc_manager.router, prefix="/api/vnc")
    app.include_router(vnc_proxy.router, prefix="/api/vnc-proxy")
    app.dependency_overrides[infrastructure_api.check_admin_permission] = lambda: True
    app.dependency_overrides[user_ssh_hosts.get_current_user] = lambda: identity
    app.dependency_overrides[vnc_proxy.require_ws_desktop] = lambda: None
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _listed(client, chat_id: str | None = None) -> set:
    response = client.get("/api/infrastructure/hosts", params={"chat_id": chat_id} if chat_id else {})
    assert response.status_code == 200, response.text
    return {host["id"] for host in response.json()["hosts"]}


def _lock_status(client, host_id: str, chat_id: str | None = None):
    params = {"session_id": host_id, **({"chat_id": chat_id} if chat_id else {})}
    state = {"owner": None, "human_active": False}
    with patch("api.vnc_proxy.get_control_lock_state", new=AsyncMock(return_value=state)):
        return client.get("/api/vnc-proxy/desktop/control/status", params=params)


def test_a_chat_scoped_host_is_listed_in_its_own_chat_only(store, client) -> None:
    assert _listed(client, "chat-a") == {store.general, store.chat_host}
    assert _listed(client, "chat-b") == {store.general}
    assert _listed(client) == {store.general}


def test_a_chat_scoped_host_resolves_for_the_desktop_in_its_own_chat_only(store, client) -> None:
    assert _lock_status(client, store.chat_host, "chat-a").status_code == 200
    assert _lock_status(client, store.chat_host, "chat-b").status_code == 404
    assert _lock_status(client, store.chat_host).status_code == 404
    assert _lock_status(client, store.general, "chat-b").status_code == 200


def test_a_chat_named_by_a_non_administrator_is_not_taken(store, client, identity) -> None:
    identity.update(_NON_ADMIN)

    assert _lock_status(client, store.chat_host, "chat-a").status_code == 404
    assert _lock_status(client, store.general).status_code == 200


class _Session:
    """Stands in for the RFB connection and records the password it was opened with."""

    passwords: list = []

    def __init__(self, host, port, password):
        _Session.passwords.append(password)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def grab_frame(self):
        return VncFrame(2, 1, bytes([255, 0, 0, 0, 255, 0]))


def _screenshot(client, host_id: str, chat_id: str | None = None):
    _Session.passwords = []
    params = {"host_id": host_id, **({"chat_id": chat_id} if chat_id else {})}
    with patch("api.vnc_host_actions.VncRfbSession", _Session):
        return client.get("/api/vnc/screenshot", params=params)


def test_the_vnc_password_is_read_in_the_hosts_own_chat(store, client) -> None:
    assert _screenshot(client, store.chat_host, "chat-a").status_code == 200
    assert _Session.passwords == [b"chat-vnc-value"]
    assert _screenshot(client, store.chat_host, "chat-b").status_code == 404
    assert _Session.passwords == []


def test_a_general_host_keeps_its_general_password_in_any_chat(store, client) -> None:
    assert _screenshot(client, store.general, "chat-a").status_code == 200
    assert _Session.passwords == [b"general-vnc-value"]


def test_a_password_of_another_scope_is_not_used(store, client) -> None:
    host = _add(store, "bare-box", "infrastructure_host", "chat-a", **_HOST_METADATA)
    _add(store, "stray-vnc", "password", vnc_host_id=host)

    response = _screenshot(client, host, "chat-a")

    assert response.status_code == 422 and "vnc_credential_missing" in response.text
    assert _Session.passwords == []


def test_an_unreadable_store_is_not_an_empty_list(store, client) -> None:
    with open(store.secrets_file, "w", encoding="utf-8") as handle:
        handle.write("not json")
    store._invalidate_cache()

    assert client.get("/api/infrastructure/hosts").status_code == 503
    assert _lock_status(client, store.general).status_code == 503


def test_an_unknown_id_is_not_a_host(store, client) -> None:
    assert _lock_status(client, SECRET_ID).status_code == 404
    with patch("api.secrets_delete_outcome.audit_secret_op", new=AsyncMock()) as audit:
        assert client.delete(f"/api/infrastructure/hosts/{SECRET_ID}").status_code == 404
    audit.assert_not_awaited()


def _delete_recorded(client, module: str, path: str):
    """What one delete route wrote: the audit calls (without the request) and the ``audit_record`` call."""
    auth = MagicMock()
    auth.get_user_from_request.return_value = _ADMIN
    with (
        patch("api.secrets.check_rate_limit", new=AsyncMock()),
        patch(f"{module}.get_auth_middleware", return_value=auth),
        patch("api.secrets_delete_outcome.audit_secret_op", new=AsyncMock()) as audit,
        patch(f"{module}.audit_record", new=MagicMock()) as record,
    ):
        response = client.delete(path)
    assert response.status_code == 200, response.text
    calls = [(call.args[0], call.args[3:], call.kwargs) for call in audit.await_args_list]
    return calls, record.call_args.kwargs


def test_deleting_a_host_writes_the_record_a_secret_delete_writes(store, client) -> None:
    other = _add(store, "second-box", "infrastructure_host", **_HOST_METADATA)
    host_calls, host_record = _delete_recorded(client, "api.infrastructure", f"/api/infrastructure/hosts/{other}")
    secret_calls, secret_record = _delete_recorded(client, "api.secrets", f"/api/secrets/{store.general}")

    assert host_calls == secret_calls
    assert [call[1] for call in host_calls] == [("attempted",), ()]
    assert host_record == {**secret_record, "resource_id": other}
    assert host_record["action"] == AuditAction.API_KEY_REVOKE and host_record["user_id"] == "user-42"
    assert other not in _listed(client)


def test_a_host_is_not_deleted_when_the_attempt_cannot_be_recorded(store, client) -> None:
    from services.audit.outcome import attempt_unrecorded

    with patch("api.secrets_delete_outcome.audit_secret_op", new=AsyncMock(side_effect=attempt_unrecorded())):
        response = client.delete(f"/api/infrastructure/hosts/{store.general}")

    assert response.status_code == 503
    assert store.general in _listed(client)


def test_a_chat_scoped_host_is_deleted_from_its_own_chat_only(store, client) -> None:
    path = f"/api/infrastructure/hosts/{store.chat_host}"
    with patch("api.secrets_delete_outcome.audit_secret_op", new=AsyncMock()):
        assert client.delete(path, params={"chat_id": "chat-b"}).status_code == 404
        assert client.delete(path, params={"chat_id": "chat-a"}).status_code == 200
    assert _listed(client, "chat-a") == {store.general}


class TestVncPasswordLookup:
    @pytest.mark.asyncio
    async def test_only_a_password_secret_linked_to_the_host_counts(self, monkeypatch):
        entries = [
            {"id": "h1", "type": "infrastructure_host", "metadata": {}},
            {"id": "a", "type": "api_key", "metadata": {VNC_COMPANION_HOST_KEY: "h1"}},
            {"id": "b", "type": "password", "metadata": {VNC_COMPANION_HOST_KEY: "other"}},
            {"id": "c", "type": "password", "metadata": {VNC_COMPANION_HOST_KEY: "h1"}},
        ]
        mgr = secrets_api.get_secrets_manager()
        monkeypatch.setattr(mgr, "list_secrets", lambda *a, **k: entries)
        monkeypatch.setattr(mgr, "get_secret", lambda sid, *a, **k: {"value": f"pw-{sid}"})
        assert await vnc_host_target._vnc_password_for(VIEWER, "h1") == b"pw-c"

    @pytest.mark.asyncio
    async def test_missing_password_is_a_stable_error_code(self, monkeypatch):
        _store_holds(monkeypatch, _entry({**SECRETS_HOST, "id": "h1"}))
        with pytest.raises(HTTPException) as exc:
            await vnc_host_target._vnc_password_for(VIEWER, "h1")
        assert exc.value.status_code == 422 and exc.value.detail["code"] == vnc_host_target.VNC_AUTH_MISSING

    @pytest.mark.asyncio
    async def test_the_store_is_read_off_the_event_loop(self, monkeypatch):
        calls = []

        async def fake_to_thread(fn, *args):
            calls.append(fn)
            return b"x"

        monkeypatch.setattr(vnc_host_target.asyncio, "to_thread", fake_to_thread)
        await vnc_host_target._vnc_password_for(VIEWER, "h1")
        assert calls == [vnc_host_target.vnc_password_of]
