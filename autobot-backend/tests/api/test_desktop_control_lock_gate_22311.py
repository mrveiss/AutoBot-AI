# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The desktop control lock follows the same rule as opening the desktop (#22311).

Acquire and release go through the production permission gate and refuse a desktop node the viewer no longer
shows. The status read stays open to a signed-in user.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.user_ssh_hosts as user_ssh_hosts
import api.vnc_proxy as vnc_proxy
import auth_rbac
from api.vnc_host_target import DESKTOP_VM_HOST_ID
from services.slm_vnc_registry import DesktopVmEndpoint

_ADMIN = {"username": "admin", "role": "admin"}
_OPERATOR = {"username": "operator", "role": "operator"}
_USER = {"username": "viewer", "role": "user"}
_NODE = DesktopVmEndpoint(node_id="n-b", credential_id="c", host="b.example.test", web_port=6090, rfb_port=5901)
_LOCK = {"success": True, "owner": "admin", "human_active": True, "message": "ok"}
_BODY = {"session_id": DESKTOP_VM_HOST_ID}


@pytest.fixture
def client(monkeypatch):
    identity = SimpleNamespace(user=dict(_ADMIN))
    monkeypatch.setattr("api.vnc_host_target.desktop_vnc_endpoint", AsyncMock(return_value=_NODE))
    monkeypatch.setattr("api.vnc_host_target._forced_read_at", float("-inf"))
    monkeypatch.setattr(vnc_proxy, "acquire_human_control", AsyncMock(return_value=_LOCK))
    monkeypatch.setattr(vnc_proxy, "release_human_control", AsyncMock(return_value=_LOCK))
    monkeypatch.setattr(
        vnc_proxy, "get_control_lock_state", AsyncMock(return_value={"owner": None, "human_active": False})
    )
    monkeypatch.setattr(vnc_proxy, "_audit_control_lock_change", AsyncMock())

    app = FastAPI()
    app.include_router(vnc_proxy.router, prefix="/api/vnc-proxy")
    app.dependency_overrides[vnc_proxy.require_ws_desktop] = lambda: None
    app.dependency_overrides[auth_rbac._request_caller] = lambda: identity.user  # only who is calling is faked
    app.dependency_overrides[user_ssh_hosts.get_current_user] = lambda: identity.user
    return TestClient(app), identity


def _post(test_client, action: str, node_id: str | None = None):
    params = {"node_id": node_id} if node_id else {}
    return test_client.post(f"/api/vnc-proxy/desktop/control/{action}", json=_BODY, params=params)


@pytest.mark.parametrize("action", ["acquire", "release"])
@pytest.mark.parametrize("caller, expected", [(_ADMIN, 200), (_OPERATOR, 200), (_USER, 403)])
def test_who_may_open_the_desktop_takes_and_hands_back_the_lock(client, action: str, caller, expected: int) -> None:
    test_client, identity = client
    identity.user = dict(caller)

    assert _post(test_client, action).status_code == expected


@pytest.mark.parametrize("action", ["acquire", "release"])
def test_a_moved_desktop_is_refused_like_a_control(client, action: str) -> None:
    test_client, _ = client

    response = _post(test_client, action, node_id="n-a")

    assert response.status_code == 409 and response.json()["detail"]["code"] == "desktop_moved", response.text
    vnc_proxy.acquire_human_control.assert_not_awaited()
    vnc_proxy.release_human_control.assert_not_awaited()


def test_the_status_read_stays_open_to_a_signed_in_user(client) -> None:
    test_client, identity = client
    identity.user = dict(_USER)

    response = test_client.get("/api/vnc-proxy/desktop/control/status", params={"session_id": DESKTOP_VM_HOST_ID})

    assert response.status_code == 200, response.text
