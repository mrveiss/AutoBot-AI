# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22311: a control acts on the desktop node the viewer shows, or not at all.

The registry is a stand-in that answers with node A until A loses its role, then with node B. The
controls go through the real routes, so the node claim travels the way the page sends it.
"""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.user_ssh_hosts as user_ssh_hosts
import api.vnc_manager as vnc_manager
from api.schemas_system import MacroAction, MacroRecording
from api.vnc_host_target import DESKTOP_VM_HOST_ID
from services.slm_vnc_registry import DesktopVmEndpoint, SlmRegistryUnavailable

NODE_A = DesktopVmEndpoint(node_id="n-a", credential_id="c-a", host="a.example.test", web_port=6090, rfb_port=5901)
NODE_B = DesktopVmEndpoint(node_id="n-b", credential_id="c-b", host="b.example.test", web_port=6090, rfb_port=5901)
_ADMIN = {"user_id": "u-1", "username": "alice", "role": "admin"}
_CLICK = {"host_id": DESKTOP_VM_HOST_ID, "x": 1, "y": 1}


class _Sessions(list):
    """Stands in for VncRfbSession and records every address a control connected to."""

    def __call__(self, address, port, password):
        self.append(address)
        session = AsyncMock()
        session.__aenter__.return_value = session
        session.__aexit__.return_value = False
        return session


@pytest.fixture
def registry(monkeypatch):
    """``registry.node`` is the eligible desktop node; ``registry.cached`` what a not-yet-refreshed read says."""

    class Registry:
        node = cached = NODE_A
        forced = 0
        down = False  # a forced read fails

        async def endpoint(self, *, force_refresh: bool = False):
            if force_refresh:
                self.forced += 1
                if self.down:
                    raise SlmRegistryUnavailable("down")
                self.cached = self.node
            return self.cached

        def move(self, node, *, cache_too: bool = True):
            self.node = node
            if cache_too:
                self.cached = node

    fake = Registry()
    monkeypatch.setattr("api.vnc_host_target._forced_read_at", float("-inf"))
    monkeypatch.setattr("api.vnc_host_target.desktop_vnc_endpoint", fake.endpoint)
    monkeypatch.setattr("api.vnc_host_target.desktop_vnc_password", AsyncMock(return_value=b"x" * 12))
    return fake


@pytest.fixture
def sessions(monkeypatch):
    fake = _Sessions()
    monkeypatch.setattr("api.vnc_host_actions.VncRfbSession", fake)
    return fake


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(vnc_manager, "is_actuation_muted", AsyncMock(return_value=False))
    app = FastAPI()
    app.include_router(vnc_manager.router, prefix="/api/vnc")
    app.dependency_overrides[vnc_manager.check_admin_permission] = lambda: True
    app.dependency_overrides[user_ssh_hosts.get_current_user] = lambda: dict(_ADMIN)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _click(client, node_id: str | None):
    return client.post("/api/vnc/click", json=_CLICK, params={"node_id": node_id} if node_id else {})


def test_a_control_for_the_node_the_viewer_shows_is_accepted(registry, sessions, client) -> None:
    response = _click(client, "n-a")

    assert response.json()["status"] == "success", response.text
    assert sessions == ["a.example.test"]


def test_a_control_is_refused_once_the_viewers_node_loses_the_role(registry, sessions, client) -> None:
    registry.move(NODE_B)

    response = _click(client, "n-a")

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "desktop_moved"
    assert sessions == []  # neither the old node nor the replacement was touched


def test_a_lost_desktop_with_no_replacement_is_the_same_refusal(registry, sessions, client) -> None:
    registry.move(None)

    response = _click(client, "n-a")

    assert response.status_code == 409 and response.json()["detail"]["code"] == "desktop_moved"
    assert sessions == []


def test_a_claimed_node_is_never_a_way_to_choose_one(registry, sessions, client) -> None:
    response = _click(client, "n-b")

    assert response.status_code == 409
    assert sessions == []


def test_a_stale_cache_does_not_refuse_a_viewer_on_the_new_node(registry, sessions, client) -> None:
    registry.move(NODE_B, cache_too=False)

    response = _click(client, "n-b")

    assert response.json()["status"] == "success", response.text
    assert sessions == ["b.example.test"]


def test_a_request_with_no_node_acts_on_the_current_desktop(registry, sessions, client) -> None:
    registry.move(NODE_B)

    response = _click(client, None)

    assert response.json()["status"] == "success", response.text
    assert sessions == ["b.example.test"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/api/vnc/screenshot", None),
        ("get", "/api/vnc/desktop/context", None),
        ("post", "/api/vnc/clipboard", {"host_id": DESKTOP_VM_HOST_ID, "content": "c"}),
        ("post", "/api/vnc/ocr", {"host_id": DESKTOP_VM_HOST_ID}),
    ],
)
def test_every_kind_of_control_answers_with_the_code(registry, sessions, client, method, path, body) -> None:
    registry.move(NODE_B)
    params = {"node_id": "n-a", "host_id": DESKTOP_VM_HOST_ID}

    with patch.dict("sys.modules", {"pytesseract": AsyncMock()}):
        response = client.request(method, path, params=params, json=body)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "desktop_moved"
    assert sessions == []


def test_repeated_wrong_claims_force_one_registry_read(registry, sessions, client) -> None:
    for _ in range(3):
        assert _click(client, "n-wrong").status_code == 409

    assert registry.forced == 1


def test_a_failed_forced_read_is_not_an_answer(registry, sessions, client) -> None:
    registry.down = True

    for _ in range(2):
        response = _click(client, "n-wrong")
        assert response.status_code == 503, response.text
        assert response.json()["detail"]["code"] == "slm_registry_unavailable"

    assert registry.forced == 1 and sessions == []


def test_macro_playback_stops_with_the_code(registry, sessions, client, monkeypatch) -> None:
    click = MacroAction(action_type="click", params={"x": 1, "y": 1}, timestamp=0.0)
    monkeypatch.setattr(vnc_manager, "_macros", {"m": MacroRecording(name="m", actions=[click, click])})
    registry.move(NODE_B)

    response = client.post(
        "/api/vnc/macro/playback", params={"name": "m", "host_id": DESKTOP_VM_HOST_ID, "node_id": "n-a"}
    )

    assert response.status_code == 409 and response.json()["detail"]["code"] == "desktop_moved", response.text
    assert sessions == []


def test_a_wait_answers_with_the_code_instead_of_timing_out(registry, sessions, client) -> None:
    registry.move(NODE_B)
    body = {"host_id": DESKTOP_VM_HOST_ID, "text": "ready", "timeout_seconds": 1}

    with patch.dict("sys.modules", {"pytesseract": AsyncMock()}):
        response = client.post("/api/vnc/wait-for-text", params={"node_id": "n-a"}, json=body)

    assert response.status_code == 409 and response.json()["detail"]["code"] == "desktop_moved", response.text
    assert sessions == []
