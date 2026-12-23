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
from services.realtime_mcp_bridge import RealtimeTool


def test_a_bridge_with_tools_yields_a_non_empty_function_tool_list():
    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    bridge = MagicMock()
    bridge.list_realtime_tools = AsyncMock(
        return_value=[RealtimeTool(name="search", description="Search", parameters=schema)]
    )
    app = FastAPI()
    app.include_router(voice.realtime_router, prefix="/api/voice")
    app.dependency_overrides[voice.get_current_user] = lambda: {"user_id": "alice", "role": "user"}

    with patch("api.voice.get_realtime_bridge", AsyncMock(return_value=bridge)):
        response = TestClient(app).get("/api/voice/realtime/tools")

    assert response.status_code == 200
    assert response.json() == {
        "tools": [{"type": "function", "name": "search", "description": "Search", "parameters": schema}]
    }
