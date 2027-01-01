# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24472: a host picked for an agent is the stored host; the browser names its id only.

Driven through the routes, over a real secrets file store in a temporary directory.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.agent_terminal_access as access
import api.agent_terminal_host_selection as host_selection
import api.secrets as secrets_api
from api.schemas_system import ChatSecretScope, SecretCreateRequest, SecretUpdateRequest
from api.secrets_defects_20557_test import _manager
from autobot_shared.ssot_ssh import DEFAULT_SSH_PORT

_ADMIN = {"username": "admin", "role": "admin", "auth_method": "session"}
_NON_ADMIN = {"username": "viewer", "role": "user", "auth_method": "session"}
_BASE = "/api/agent-terminal/host-selection"
#: What a browser could add to its answer; none of it may reach the record.
_BROWSER_DETAILS = {"host_name": "typed", "host": "typed.example.test", "ssh_port": 2200, "username": "typed-user"}


def _metadata(name: str) -> dict:
    """A complete host, as the store demands one at creation."""
    return {"host": f"{name}.example.test", "ssh_port": 2222, "username": "deploy", "capabilities": ["ssh"]}


def _add(manager, name: str, chat_id: str | None = None) -> str:
    request = SecretCreateRequest(
        name=name,
        type="infrastructure_host",
        scope=ChatSecretScope.CHAT if chat_id else ChatSecretScope.GENERAL,
        chat_id=chat_id,
        value="x" * 12,
        metadata=_metadata(name),
    )
    return manager.create_secret(request).id


def _stored_as(manager, host_id: str, **changes) -> str:
    """Rewrite a stored host's metadata; an update does not run the completeness check of creation."""
    metadata = {**_metadata("changed-box"), **changes}
    manager.update_secret(host_id, SecretUpdateRequest(metadata=metadata))
    return host_id


@pytest.fixture
def hosts(tmp_path, monkeypatch):
    """A real store: a general host, one of chat ``chat-a`` and one of chat ``chat-b``."""
    manager = _manager(tmp_path)
    monkeypatch.setattr(secrets_api, "secrets_manager", manager)
    return SimpleNamespace(
        manager=manager,
        general=_add(manager, "general-box"),
        own_chat=_add(manager, "own-box", "chat-a"),
        other_chat=_add(manager, "other-box", "chat-b"),
    )


@pytest.fixture
def identity():
    return dict(_ADMIN)


@pytest.fixture
def client(identity, monkeypatch):
    """The routes, for a session of the caller's that chat ``chat-a`` drives."""
    monkeypatch.setattr(host_selection, "_pending_host_selections", {})
    session = SimpleNamespace(owner="viewer", conversation_id="chat-a")
    app = FastAPI()
    app.include_router(host_selection.router, prefix="/api/agent-terminal")
    app.dependency_overrides[access.get_current_user] = lambda: identity
    app.dependency_overrides[access.get_agent_terminal_service] = lambda: SimpleNamespace(
        get_session=AsyncMock(return_value=session)
    )
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _pending(client) -> str:
    response = client.post(f"{_BASE}/request", json={"agent_session_id": "s-1", "command": "uptime"})
    assert response.status_code == 200, response.text
    return response.json()["request_id"]


def _select(client, request_id: str, host_id: str, **params):
    return client.post(f"{_BASE}/{request_id}/select", params={"host_id": host_id, **params})


def _record(request_id: str) -> dict:
    return host_selection._pending_host_selections[request_id]


def test_the_stored_host_wins_over_what_the_browser_sends(hosts, client) -> None:
    request_id = _pending(client)

    response = _select(client, request_id, hosts.general, **_BROWSER_DETAILS)

    assert response.status_code == 200, response.text
    stored = {"host": "general-box.example.test", "ssh_port": 2222, "username": "deploy"}
    assert response.json()["connection_info"] == stored
    assert response.json()["selected_host_name"] == "general-box"
    assert client.get(f"{_BASE}/{request_id}").json()["connection_info"] == stored


def test_the_chat_is_the_one_of_the_agent_session(hosts, client) -> None:
    own, other = _pending(client), _pending(client)

    assert _select(client, own, hosts.own_chat).status_code == 200
    assert _select(client, other, hosts.other_chat, chat_id="chat-b").status_code == 404
    assert _record(other)["status"] == "pending_selection"


def test_an_unknown_host_and_one_the_caller_cannot_use_get_the_same_answer(hosts, client, identity) -> None:
    request_id = _pending(client)
    unknown = _select(client, request_id, "no-such-host")
    identity.update(_NON_ADMIN)
    not_usable = _select(client, request_id, hosts.general)

    assert unknown.status_code == not_usable.status_code == 404
    assert unknown.json() == not_usable.json()
    assert unknown.json()["detail"] == host_selection.ERR_HOST_NOT_AVAILABLE
    assert _record(request_id)["status"] == "pending_selection"
    assert _record(request_id)["connection_info"] is None


@pytest.mark.parametrize(
    ("changes", "sentence"),
    [
        ({"username": None}, host_selection.ERR_HOST_WITHOUT_USERNAME),
        ({"username": "  "}, host_selection.ERR_HOST_WITHOUT_USERNAME),
        ({"username": 7}, host_selection.ERR_HOST_WITHOUT_USERNAME),
        ({"host": ""}, host_selection.ERR_HOST_WITHOUT_ADDRESS),
        ({"capabilities": ["vnc"]}, host_selection.ERR_HOST_WITHOUT_SSH),
        ({"capabilities": None}, host_selection.ERR_HOST_WITHOUT_SSH),
    ],
    ids=["no-user-name", "blank-user-name", "user-name-no-string", "no-address", "vnc-only", "no-capabilities"],
)
def test_a_host_that_lacks_something_is_refused_and_says_what(hosts, client, changes, sentence) -> None:
    host_id = _stored_as(hosts.manager, hosts.general, **changes)
    request_id = _pending(client)

    response = _select(client, request_id, host_id, username="root", host="typed.example.test")

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == sentence
    assert _record(request_id)["status"] == "pending_selection"
    assert _record(request_id)["connection_info"] is None


def test_a_host_stored_with_no_port_gets_the_default_one(hosts, client) -> None:
    host_id = _stored_as(hosts.manager, hosts.general, ssh_port=None)

    response = _select(client, _pending(client), host_id)

    assert response.status_code == 200, response.text
    assert response.json()["connection_info"]["ssh_port"] == DEFAULT_SSH_PORT


def test_the_hosts_details_are_read_back_by_an_administrator_only(hosts, client, identity) -> None:
    request_id = _pending(client)
    assert _select(client, request_id, hosts.general).status_code == 200

    as_admin = client.get(f"{_BASE}/{request_id}").json()
    identity.update(_NON_ADMIN)  # the session's owner
    as_owner = client.get(f"{_BASE}/{request_id}").json()

    assert as_admin["selected_host_name"] == "general-box"
    assert as_admin["connection_info"]["host"] == "general-box.example.test"
    assert (as_owner["status"], as_owner["selected_host_id"]) == ("selected", hosts.general)
    assert as_owner["selected_host_name"] is None
    assert as_owner["connection_info"] is None


def test_a_remembered_choice_keeps_nothing_the_browser_sent_but_the_id(hosts, client) -> None:
    request_id = _pending(client)

    assert _select(client, request_id, hosts.general, remember_choice=True, **_BROWSER_DETAILS).status_code == 200

    record = _record(request_id)
    assert record["remember_choice"] is True
    assert record["selected_host_id"] == hosts.general
    assert not any(str(value) in repr(record) for value in _BROWSER_DETAILS.values())


def test_an_unreadable_store_is_not_an_unknown_host(hosts, client, monkeypatch) -> None:
    request_id = _pending(client)

    def _broken(**_kwargs):
        raise OSError("unreadable")

    monkeypatch.setattr(secrets_api.secrets_manager, "list_secrets", _broken)
    response = _select(client, request_id, hosts.general)

    assert response.status_code == 503, response.text
    assert response.json()["detail"] == host_selection.ERR_HOSTS_UNREADABLE
    assert _record(request_id)["status"] == "pending_selection"
