# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The server alone decides the realtime session: model, tools and tool choice (#23697, #23707)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.realtime_session import router
from api.user_management.dependencies import get_current_user
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.ssot_config import get_config
from services.realtime_mcp_bridge import RealtimeMCPBridge, RealtimeTool, ToolDiscoveryError
from tests.helpers._voice_realtime_fakes import calls_over_fake_redis, realtime_price, saved_switch_in_memory

_EVERY_TOOL = [RealtimeTool(name="search", description="Search"), RealtimeTool(name="shell", description="Run")]
_BUNDLES = {"narrow": ["search"], "wide": ["search", "shell"]}
_BUNDLE_OF_USER = {"alice": "narrow", "root": "wide"}
_BROWSER_SESSION = '{"model": "browser-choice", "tools": [{"name": "shell"}], "tool_choice": "required"}'


@pytest.fixture(autouse=True)
def _chosen_provider_and_bundles(monkeypatch):
    monkeypatch.setattr("voice_processing.realtime.registry._config_selected", lambda: "openai")
    saved_switch_in_memory(monkeypatch)
    calls_over_fake_redis(monkeypatch)
    monkeypatch.setattr("api.realtime_session.complete_price", AsyncMock(return_value=realtime_price()))

    async def bundle_for(user_id, role="user"):
        return _BUNDLE_OF_USER[user_id], "user_override"

    def filtered(names, bundle, is_admin, disabled_tools=None):
        return [name for name in names if name in _BUNDLES[bundle]]

    monkeypatch.setattr("api.redis_mcp.rbac.resolve_bundle_for_user", bundle_for)
    monkeypatch.setattr("services.realtime_mcp_bridge._get_filter_tools_for_bundle", lambda: filtered)
    monkeypatch.setattr(RealtimeMCPBridge, "_discover_tools", AsyncMock(return_value=list(_EVERY_TOOL)))


def _open(user_id: str, *statuses: int):
    """One handshake as *user_id*, with the provider stubbed: the response and what was sent upstream."""
    from autobot_shared.http_client import get_http_client

    app = FastAPI()
    app.include_router(router, prefix="/api/voice/realtime")
    app.dependency_overrides[get_current_user] = lambda: {"user_id": user_id, "role": "user"}
    upstream = MagicMock()
    sdp = {"read": AsyncMock(return_value=b"v=0"), "headers": {"Location": "/v1/realtime/calls/rtc_1"}}
    answers = [MagicMock(status=status, **sdp) for status in statuses or (201,)]
    upstream.__aenter__ = AsyncMock(side_effect=answers)
    upstream.__aexit__ = AsyncMock(return_value=False)
    key = patch("voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test")
    with key, patch.object(get_http_client(), "tracked_request", return_value=upstream) as sent:
        response = TestClient(app).post(
            "/api/voice/realtime/session",
            data={"sdp": "v=0", "provider": "openai", "session": _BROWSER_SESSION},
        )
    return response, sent


def _session_sent(sent) -> dict:
    fields = {options["name"]: value for options, _headers, value in sent.call_args.kwargs["data"]._fields}
    assert set(fields) == {"sdp", "session"}
    return json.loads(fields["session"])


@pytest.mark.parametrize("user_id,tools", [("alice", ["search"]), ("root", ["search", "shell"])])
def test_the_handshake_session_holds_only_the_tools_the_signed_in_user_may_use(user_id, tools):
    response, sent = _open(user_id)

    session = _session_sent(sent)
    assert response.status_code == 200 and "x-realtime-tools" not in response.headers
    assert [tool["name"] for tool in session["tools"]] == tools
    assert {tool["type"] for tool in session["tools"]} == {"function"}
    assert session["tool_choice"] == "auto"


def test_nothing_the_browser_sends_reaches_the_provider_session():
    _, sent = _open("alice")

    (method, url), kwargs = sent.call_args.args, sent.call_args.kwargs
    session = _session_sent(sent)
    assert method == "POST"
    assert url == get_config().llm.openai_endpoint.rstrip("/") + "/realtime/calls"
    assert "OpenAI-Beta" not in kwargs["headers"]
    assert kwargs["guard_egress"] is EGRESS_POLICY and kwargs["allow_redirects"] is False
    assert set(session) == {"type", "model", "tools", "tool_choice"} and session["type"] == "realtime"
    assert session["model"] != "browser-choice"


def test_tools_that_cannot_be_listed_open_the_session_with_none_and_say_so(monkeypatch):
    monkeypatch.setattr(RealtimeMCPBridge, "_discover_tools", AsyncMock(side_effect=ToolDiscoveryError("none")))

    response, sent = _open("alice")

    session = _session_sent(sent)
    assert response.headers["x-realtime-tools"] == "unavailable"
    assert session["tools"] == [] and session["tool_choice"] == "none"


def test_a_session_refused_with_tools_is_tried_once_without_and_says_so():
    response, sent = _open("alice", 400, 201)

    assert response.status_code == 200 and response.headers["x-realtime-tools"] == "unavailable"
    assert sent.call_count == 2
    assert _session_sent(sent)["tools"] == [] and _session_sent(sent)["tool_choice"] == "none"


@pytest.mark.parametrize("status", [401, 429, 500])
def test_authentication_quota_and_server_errors_are_not_tried_again(status):
    response, sent = _open("alice", status, 201)

    assert response.status_code == 502 and sent.call_count == 1


@pytest.mark.asyncio
async def test_every_provider_is_handed_the_same_tools(monkeypatch):
    """The tool list is the route's, not a provider's: any provider gets the same one (#9025)."""
    from api.realtime_session import create_realtime_session

    handed = []
    for provider_id in ("openai", "gemini"):
        negotiation = MagicMock(answer=b"answer", media_type="application/sdp", headers={}, call_id="rtc_1")
        provider = MagicMock(provider_id=provider_id, negotiate=AsyncMock(return_value=negotiation))
        monkeypatch.setattr("api.realtime_session.get_active_realtime_provider", lambda provider=provider: provider)
        monkeypatch.setattr("api.realtime_session._start_telemetry", AsyncMock())
        await create_realtime_session(sdp="v=0", provider=provider_id, current_user={"user_id": "alice"})
        handed.append(provider.negotiate.await_args.kwargs["tools"])

    assert handed[0] == handed[1] and [tool["name"] for tool in handed[0]] == ["search"]


@pytest.mark.asyncio
async def test_a_caller_with_no_user_id_is_offered_no_tool(monkeypatch):
    from api.realtime_session import create_realtime_session

    negotiation = MagicMock(answer=b"answer", media_type="application/sdp", headers={}, call_id="rtc_1")
    provider = MagicMock(provider_id="openai", negotiate=AsyncMock(return_value=negotiation))
    monkeypatch.setattr("api.realtime_session.get_active_realtime_provider", lambda: provider)
    monkeypatch.setattr("api.realtime_session._start_telemetry", AsyncMock())
    monkeypatch.setattr("api.realtime_session._require_known_price", AsyncMock())
    bridge = MagicMock(list_realtime_tools=AsyncMock())
    monkeypatch.setattr("services.realtime_mcp_bridge.get_realtime_bridge", AsyncMock(return_value=bridge))

    await create_realtime_session(sdp="v=0", provider="openai", current_user={"role": "user"})

    bridge.list_realtime_tools.assert_not_awaited()
    assert provider.negotiate.await_args.kwargs["tools"] == []


@pytest.mark.asyncio
async def test_the_model_is_read_once_for_the_price_the_session_and_the_record(monkeypatch):
    from api.realtime_session import create_realtime_session

    negotiation = MagicMock(answer=b"answer", media_type="application/sdp", headers={}, call_id="rtc_1")
    provider = MagicMock(provider_id="openai", negotiate=AsyncMock(return_value=negotiation))
    priced, recorded = AsyncMock(), AsyncMock()
    monkeypatch.setattr("api.realtime_session.get_active_realtime_provider", lambda: provider)
    monkeypatch.setattr("api.realtime_session._get_model", MagicMock(side_effect=["first", "second", "third"]))
    monkeypatch.setattr("api.realtime_session._require_known_price", priced)
    monkeypatch.setattr("api.realtime_session._start_telemetry", recorded)

    await create_realtime_session(sdp="v=0", provider="openai", current_user={"user_id": "alice"})

    priced.assert_awaited_once_with("first")
    assert provider.negotiate.await_args.kwargs["model"] == "first"
    assert recorded.await_args.args[2] == "first"
