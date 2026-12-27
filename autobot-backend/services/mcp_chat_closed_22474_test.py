# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tools closed to chat stay closed at the dispatcher and the route gate, authentication on or off (#22474)."""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

import auth_rbac
from api.schemas_system import VNCStatusRequest
from services import mcp_admin_access
from services.mcp_dispatch import MCPDispatcher
from services.mcp_tool_routes import run_agent_id, run_task_id
from services.run_jwt import mint_run_jwt
from tests.conftest import load_real_auth_middleware

CHAT_USER = "11111111-1111-1111-1111-111111111111"
ROUTES = [
    ("browser_mcp", "navigate", {"url": "https://example.com"}),
    ("vnc_mcp", "desktop_keyboard_type", {"text": "x"}),
]


@contextmanager
def _stores():
    with (
        patch("services.mcp_admin_access.current_role_of", AsyncMock(return_value="admin")),
        patch("services.mcp_admin_access.record_committed", AsyncMock(return_value=True)) as recorded,
        patch("services.run_jwt._is_denied", AsyncMock(return_value=False)),
    ):
        yield recorded


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_on", [True, False], ids=["auth-on", "auth-off"])
@pytest.mark.parametrize(("bridge", "tool"), [(b, t) for b, t, _ in ROUTES] + [("database_mcp", "database_query")])
async def test_the_dispatcher_gives_a_closed_tool_no_role(bridge: str, tool: str, auth_on: bool) -> None:
    auth = SimpleNamespace(enable_auth=auth_on)
    with _stores(), patch("auth_middleware.get_auth_middleware", return_value=auth, create=True):
        assert await mcp_admin_access.role_for_dispatch(CHAT_USER, "admin", bridge, tool) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_off", [False, True], ids=["auth-on", "auth-off"])
@pytest.mark.parametrize(("bridge", "tool", "body"), ROUTES, ids=["browser", "desktop-input"])
async def test_the_route_gate_refuses_a_run_token_for_a_closed_tool(
    monkeypatch, bridge: str, tool: str, body: dict, auth_off: bool
) -> None:
    real = load_real_auth_middleware()  # under pytest ``auth_middleware`` is a stub that admits everyone
    monkeypatch.setenv("RUN_JWT_SECRET", "x" * 48)
    person = {"role": "admin", "username": "dev"} if auth_off else None
    middleware = SimpleNamespace(get_user_from_request=lambda _r: person)
    monkeypatch.setattr(real, "get_auth_middleware", lambda: middleware)
    module = importlib.import_module(f"api.{bridge}")
    name = bridge.removesuffix("_mcp")
    app = FastAPI()
    app.include_router(module.router, prefix=f"/api/{name}")
    for captured in (getattr(module, "check_admin_permission", None), auth_rbac.check_admin_permission):
        app.dependency_overrides[captured] = real.check_admin_permission
    token = mint_run_jwt(
        "r1", run_task_id(tool), run_agent_id(bridge), "default", ["task:read"], user_id=CHAT_USER, user_role="admin"
    )

    with _stores() as recorded:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {token}"}
            reply = await client.post(f"/api/{name}/mcp/{tool}", json=body, headers=headers)

    assert reply.status_code == 401
    assert [call.args[0].outcome for call in recorded.await_args_list] == ["denied"]


@pytest.mark.parametrize("value", ["../x", "browser/status", "other", ""])
def test_the_vnc_status_tool_takes_only_the_known_connection_types(value: str) -> None:
    with pytest.raises(ValidationError):
        VNCStatusRequest(vnc_type=value)


def test_the_known_connection_types_are_accepted() -> None:
    assert [VNCStatusRequest(vnc_type=t).vnc_type for t in ("browser", "desktop")] == ["browser", "desktop"]


@pytest.mark.asyncio
async def test_an_http_client_call_with_no_run_token_is_not_sent() -> None:
    client = MagicMock()
    with (
        patch("services.mcp_dispatch.get_http_client", return_value=client),
        patch.object(MCPDispatcher, "_mint_bridge_jwt", return_value=None),
    ):
        result = await MCPDispatcher()._call_bridge("http_get", "http_client_mcp", "/api/http_client/mcp/get", {})

    assert not result["success"]
    assert not client.method_calls
