# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The agent's desktop tools and the desktop page use one control lock (#12002).

The lock is taken and released through the page's own routes, and the tools are called both directly and the way a
worker runs them: with what the backend read sent beside the call. Faked: Redis, the caller, the node and xdotool.
"""

from contextlib import nullcontext
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.desktop_control_lock as control_lock
import api.user_ssh_hosts as user_ssh_hosts
import api.vnc_mcp as vnc_mcp
import api.vnc_proxy as vnc_proxy
import auth_rbac
from api.desktop_control_lock_test import FakeAsyncRedis
from api.schemas_system import (
    DesktopControlStatusRequest,
    DesktopKeyboardTypeRequest,
    DesktopMouseClickRequest,
    DesktopSpecialKeyRequest,
)
from api.vnc_host_target import DESKTOP_VM_HOST_ID
from services.worker_call_context import read_call_context, sent_call_context

_ADMIN = {"username": "admin", "role": "admin"}
_INPUTS = {
    "desktop_mouse_click": DesktopMouseClickRequest(x=1, y=1, session_id="any"),
    "desktop_keyboard_type": DesktopKeyboardTypeRequest(text="a", session_id="any"),
    "desktop_special_key": DesktopSpecialKeyRequest(key="Return", session_id="any"),
}


@pytest.fixture
def redis(monkeypatch):
    fake = FakeAsyncRedis()
    monkeypatch.setattr(control_lock, "get_async_redis_client", AsyncMock(return_value=fake))
    return fake


@pytest.fixture
def xdotool(monkeypatch):
    sent = MagicMock(return_value={"status": "success", "message": "done"})
    monkeypatch.setattr(vnc_mcp, "_run_xdotool_cmd", sent)
    return sent


@pytest.fixture
def page(monkeypatch, redis):
    """The desktop page's lock routes, as the built-in desktop uses them."""
    monkeypatch.setattr(vnc_proxy, "_audit_control_lock_change", AsyncMock())
    app = FastAPI()
    app.include_router(vnc_proxy.router, prefix="/api/vnc-proxy")
    app.dependency_overrides[vnc_proxy.require_ws_desktop] = lambda: None
    app.dependency_overrides[auth_rbac._request_caller] = lambda: _ADMIN
    app.dependency_overrides[user_ssh_hosts.get_current_user] = lambda: _ADMIN
    return TestClient(app)


def _page_lock(page, action: str) -> None:
    response = page.post(f"/api/vnc-proxy/desktop/control/{action}", json={"session_id": DESKTOP_VM_HOST_ID})
    assert response.status_code == 200, response.text


async def _run(tool: str, request, *, in_worker: bool) -> dict:
    sent = await read_call_context("vnc_mcp", tool, request.model_dump()) if in_worker else None
    with sent_call_context(sent) if in_worker else nullcontext():
        return await getattr(vnc_mcp, f"{tool}_mcp")(request)


@pytest.mark.parametrize("in_worker", [False, True])
@pytest.mark.parametrize("tool", sorted(_INPUTS))
async def test_a_lock_taken_on_the_page_stops_the_tool_until_released(page, xdotool, tool, in_worker) -> None:
    _page_lock(page, "acquire")
    held = await _run(tool, _INPUTS[tool], in_worker=in_worker)
    xdotool.assert_not_called()
    _page_lock(page, "release")
    free = await _run(tool, _INPUTS[tool], in_worker=in_worker)

    assert (held["success"], held["message"]) == (False, control_lock.MUTED_BY_PERSON)
    assert free["success"] is True
    xdotool.assert_called_once()


@pytest.mark.parametrize("in_worker", [False, True])
@pytest.mark.parametrize("tool", sorted(_INPUTS))
async def test_a_tool_refuses_when_the_lock_cannot_be_read(monkeypatch, xdotool, tool, in_worker) -> None:
    monkeypatch.setattr(control_lock, "get_async_redis_client", AsyncMock(return_value=None))

    answer = await _run(tool, _INPUTS[tool], in_worker=in_worker)

    assert (answer["success"], answer["message"]) == (False, control_lock.LOCK_UNREADABLE)
    assert answer["message"] != control_lock.MUTED_BY_PERSON
    xdotool.assert_not_called()


async def test_a_worker_sent_no_lock_entry_refuses(redis, xdotool) -> None:
    with sent_call_context({}):
        answer = await vnc_mcp.desktop_mouse_click_mcp(_INPUTS["desktop_mouse_click"])

    assert answer["message"] == control_lock.LOCK_UNREADABLE
    xdotool.assert_not_called()


async def test_a_lock_on_another_host_does_not_stop_the_tool(redis, xdotool) -> None:
    await control_lock.acquire_human_control("another-host", "alice")

    answer = await _run("desktop_mouse_click", _INPUTS["desktop_mouse_click"], in_worker=True)

    assert answer["success"] is True
    xdotool.assert_called_once()


@pytest.mark.parametrize("in_worker", [False, True])
async def test_the_status_tool_reports_the_pages_lock(page, in_worker) -> None:
    _page_lock(page, "acquire")

    answer = await _run("desktop_control_status", DesktopControlStatusRequest(session_id="any"), in_worker=in_worker)

    assert (answer["session_id"], answer["owner"], answer["human_active"]) == (DESKTOP_VM_HOST_ID, "admin", True)


async def test_the_status_tool_says_when_the_lock_cannot_be_read(monkeypatch) -> None:
    monkeypatch.setattr(control_lock, "get_async_redis_client", AsyncMock(return_value=None))

    answer = await _run("desktop_control_status", DesktopControlStatusRequest(), in_worker=False)

    assert "could not be read" in answer["message"]
