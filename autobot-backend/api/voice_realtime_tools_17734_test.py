# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``GET /voice/realtime/tools`` answers in the shape ``session.update`` consumes (#17734)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import voice
from services.realtime_mcp_bridge import RealtimeMCPBridge, RealtimeTool


def _get_tools(bridge):
    app = FastAPI()
    app.include_router(voice.realtime_router, prefix="/api/voice")
    app.dependency_overrides[voice.get_current_user] = lambda: {"user_id": "alice", "role": "user"}
    with patch("api.voice.get_realtime_bridge", AsyncMock(return_value=bridge)):
        return TestClient(app, raise_server_exceptions=False).get("/api/voice/realtime/tools")


def test_a_bridge_with_tools_yields_a_non_empty_function_tool_list():
    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    bridge = MagicMock()
    bridge.list_realtime_tools = AsyncMock(
        return_value=[RealtimeTool(name="search", description="Search", parameters=schema)]
    )
    response = _get_tools(bridge)

    assert response.status_code == 200
    assert response.json() == {
        "tools": [{"type": "function", "name": "search", "description": "Search", "parameters": schema}]
    }


def test_servers_that_do_not_answer_are_a_failure_not_an_empty_toolset():
    client = MagicMock()
    client.__aenter__ = AsyncMock(side_effect=ConnectionRefusedError("down"))
    client.__aexit__ = AsyncMock(return_value=False)
    resolved = AsyncMock(return_value=("voice_safe", "role_default"))
    own_setting = patch("api.redis_mcp.rbac.resolve_bundle_for_user", resolved)
    with own_setting, patch("services.realtime_mcp_bridge._get_mcp_client_class", return_value=lambda uri: client):
        response = _get_tools(RealtimeMCPBridge(server_uris=["http://mcp.invalid"]))

    assert response.status_code == 500
