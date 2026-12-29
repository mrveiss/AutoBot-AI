# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A WebSocket route on a guarded router is refused even if its author wrote no check (#14963).

Only the two places that read a credential are stood in for. The routes opened here have no check of their own, or have
it switched off, so a refusal can come from the router's guard alone.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api import advanced_control, terminal, vnc_proxy, ws_security
from autobot_shared.auth.device_capabilities import DeviceCapability

_POLICY_VIOLATION = 1008
_DEVICE = {"device_id": "dev-1", "username": "device:dev-1", "role": "device"}
_REMOTE_CONTROL = {
    "terminal": terminal.router,
    "vnc proxy": vnc_proxy.router,
    "advanced control": advanced_control.router,
}


def _user(role: str) -> dict:
    return {"username": f"{role}-user", "role": role}


@pytest.fixture
def caller(monkeypatch):
    """Say who calls: a user, a paired device with or without its capabilities, or nobody.

    The returned mock is the question about the device's capabilities.
    """

    def set_caller(user: dict | None = None, device: dict | None = None, granted: bool = False) -> AsyncMock:
        decision = SimpleNamespace(granted=granted, describe=lambda: "missing_capability")
        monkeypatch.setattr(ws_security, "_resolve_ws_user", AsyncMock(return_value=user))
        monkeypatch.setattr(ws_security, "_resolve_ws_device_credential", AsyncMock(return_value=device))
        evaluated = AsyncMock(return_value=decision)
        monkeypatch.setattr("services.device_capabilities.evaluate_device_capabilities", evaluated)
        return evaluated

    set_caller()
    return set_caller


def _client(dependencies: list) -> TestClient:
    """A router with these dependencies and two routes that ask nobody for anything."""
    router = APIRouter(dependencies=dependencies)

    @router.websocket("/new")
    async def new_socket(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("reached")
        await websocket.close()

    @router.get("/page")
    async def page() -> dict[str, str]:
        return {"page": "served"}

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _opened(client: TestClient, path: str = "/new", **headers: str) -> bool:
    """Whether the handler ran; a refusal must be one of the handshake, with the policy code."""
    try:
        with client.websocket_connect(path, headers=headers) as socket:
            return socket.receive_text() == "reached"
    except WebSocketDisconnect as closed:
        assert closed.code == _POLICY_VIOLATION
        return False


def test_a_route_without_a_guard_is_open_so_the_refusals_below_come_from_the_guard(caller) -> None:
    assert _opened(_client([]))


@pytest.mark.parametrize("router", _REMOTE_CONTROL.values(), ids=_REMOTE_CONTROL)
def test_a_new_route_on_a_remote_control_router_refuses_an_unknown_caller(caller, router) -> None:
    client = _client(router.dependencies)
    assert not _opened(client)
    caller(user=_user("admin"))
    assert _opened(client)


@pytest.mark.parametrize(
    ("module", "router", "path"),
    [
        (terminal, terminal.router, "/ws/some-session"),
        (terminal, terminal.router, "/ws/ssh/some-host"),
        (vnc_proxy, vnc_proxy.router, "/desktop/websockify"),
        (advanced_control, advanced_control.router, "/ws/desktop/some-session"),
        (advanced_control, advanced_control.router, "/ws/monitoring"),
    ],
    ids=["terminal", "ssh terminal", "vnc proxy", "desktop streaming", "monitoring"],
)
def test_an_existing_route_is_refused_with_its_own_checks_switched_off(
    caller, monkeypatch, module, router, path
) -> None:
    accepted = AsyncMock()
    monkeypatch.setattr(module, "accept_websocket", accepted)
    asked = AsyncMock(return_value=True)
    monkeypatch.setattr(module, "enforce_ws_origin", asked)
    app = FastAPI()
    app.include_router(router)
    assert not _opened(TestClient(app), path)
    asked.assert_not_awaited()  # the handler never ran
    accepted.assert_not_awaited()


def test_an_error_while_reading_the_identity_is_a_refusal(caller, monkeypatch) -> None:
    client = _client([Depends(ws_security.require_ws_terminal)])
    monkeypatch.setattr(ws_security, "_resolve_ws_user", AsyncMock(side_effect=ConnectionError("store down")))
    assert not _opened(client)


def test_a_page_of_another_site_is_refused_with_a_valid_login(caller) -> None:
    caller(user=_user("admin"))
    client = _client([Depends(ws_security.require_ws_terminal)])
    assert _opened(client)
    assert not _opened(client, origin="https://elsewhere.example")


@pytest.mark.parametrize(("role", "opened"), [("operator", True), ("user", False), ("readonly", False)])
def test_the_desktop_guard_asks_for_the_role_permission(caller, role: str, opened: bool) -> None:
    caller(user=_user(role))
    assert _opened(_client([Depends(ws_security.require_ws_desktop)])) is opened


@pytest.mark.parametrize("granted", [True, False])
def test_a_paired_device_needs_the_capabilities_of_the_router(caller, granted: bool) -> None:
    caller(device=_DEVICE, granted=granted)
    assert _opened(_client([Depends(ws_security.require_ws_desktop)])) is granted


@pytest.mark.parametrize(
    ("guard", "capabilities"),
    [
        (ws_security.require_ws_terminal, {DeviceCapability.TERMINAL}),
        (ws_security.require_ws_desktop, {DeviceCapability.DESKTOP_VIEW, DeviceCapability.DESKTOP_INPUT}),
    ],
    ids=["terminal", "desktop"],
)
def test_each_guard_asks_for_its_own_capabilities(caller, guard, capabilities: set) -> None:
    evaluated = caller(device=_DEVICE, granted=True)
    assert _opened(_client([Depends(guard)]))
    (device_id, asked), _kwargs = evaluated.await_args
    assert (device_id, set(asked)) == (_DEVICE["device_id"], capabilities)


def test_a_guard_that_names_no_capability_admits_no_device(caller) -> None:
    client = _client([Depends(ws_security.ws_guard())])
    caller(device=_DEVICE, granted=True)
    assert not _opened(client)
    caller(user=_user("user"))
    assert _opened(client)


def test_a_page_on_the_same_router_is_not_touched(caller) -> None:
    assert _client([Depends(ws_security.require_ws_desktop)]).get("/page").json() == {"page": "served"}
