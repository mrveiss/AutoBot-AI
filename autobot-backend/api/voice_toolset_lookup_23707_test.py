# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""When a user's voice tool set cannot be read, no tools are offered (#23707)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import voice
from api.realtime_session import ToolCallRequest, _session_tools, call_realtime_tool
from api.voice_bundle_admin import bundle_me_router, get_current_user
from services.realtime_mcp_bridge import RealtimeMCPBridge, RealtimeTool

_USER = {"user_id": "alice", "role": "user"}
_UNAVAILABLE = "Voice tools are unavailable at the moment"


def _session_with(row):
    result = MagicMock()
    result.fetchone.return_value = row
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = AsyncMock(return_value=result)
    return session


@pytest.fixture(autouse=True)
def _one_discovered_tool(monkeypatch):
    tools = [RealtimeTool(name="redis_get", description="Read")]
    monkeypatch.setattr(RealtimeMCPBridge, "_discover_tools", AsyncMock(return_value=tools))


@pytest.fixture(params=["lookup fails", "name is not a bundle"])
def unreadable(request):
    kwargs = {"side_effect": OSError("secret-host refused")}
    if request.param == "name is not a bundle":
        kwargs = {"return_value": _session_with(("voice_nonsense",))}
    with patch("user_management.database.db_session_context", **kwargs):
        yield


@pytest.mark.asyncio
async def test_the_session_is_opened_with_no_tools_listed(unreadable):
    provider = MagicMock()
    provider.capabilities.supports_tools = True

    assert await _session_tools(provider, _USER) is None


def test_the_tool_list_route_offers_nothing(unreadable):
    app = FastAPI()
    app.include_router(voice.realtime_router, prefix="/api/voice")
    app.dependency_overrides[voice.get_current_user] = lambda: _USER
    with patch("api.voice.get_realtime_bridge", AsyncMock(return_value=RealtimeMCPBridge())):
        response = TestClient(app, raise_server_exceptions=False).get("/api/voice/realtime/tools")

    assert response.status_code == 503 and "redis_get" not in response.text


@pytest.mark.asyncio
async def test_running_a_tool_is_refused_and_nothing_reaches_the_transport(unreadable):
    transport = AsyncMock()
    body = ToolCallRequest(call_id="c1", name="redis_get", arguments={})
    with patch.object(RealtimeMCPBridge, "_call_via_transport", transport):
        with pytest.raises(HTTPException) as refused:
            await call_realtime_tool(body, current_user=_USER)

    assert refused.value.status_code == 503
    transport.assert_not_awaited()


def test_the_resolved_bundle_page_answers_503_without_the_error_text(unreadable):
    app = FastAPI()
    app.include_router(bundle_me_router, prefix="/api/voice")
    app.dependency_overrides[get_current_user] = lambda: _USER

    response = TestClient(app, raise_server_exceptions=False).get("/api/voice/realtime/bundle/me")

    assert response.status_code == 503
    assert response.json() == {"detail": _UNAVAILABLE}


@pytest.mark.asyncio
async def test_without_an_own_setting_the_role_default_tools_are_offered():
    with patch("user_management.database.db_session_context", return_value=_session_with(None)):
        tools = await RealtimeMCPBridge().list_realtime_tools(user_id="alice", role="user")

    assert [tool.name for tool in tools] == ["redis_get"]
