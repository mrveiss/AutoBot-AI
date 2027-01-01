# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The call id read from a negotiation, and the request that ends a call."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EGRESS_POLICY
from voice_processing.realtime import openai_provider
from voice_processing.realtime.base import RealtimeProviderError
from voice_processing.realtime.openai_provider import OpenAIRealtimeProvider


def _upstream(monkeypatch, status: int, headers: dict | None = None) -> MagicMock:
    """Patch the shared HTTP client to answer *status*; returns the mocked ``tracked_request``."""
    reply = MagicMock(status=status, headers=headers or {}, read=AsyncMock(return_value=b"v=0"))
    context = MagicMock(__aenter__=AsyncMock(return_value=reply), __aexit__=AsyncMock(return_value=False))
    request = MagicMock(return_value=context)
    monkeypatch.setattr(get_http_client(), "tracked_request", request)
    monkeypatch.setattr(OpenAIRealtimeProvider, "_api_key", staticmethod(lambda: "sk-test-key"))
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "location,expected",
    [
        ("/v1/realtime/calls/rtc_123", "rtc_123"),
        ("https://api.example.com/v1/realtime/calls/rtc_123", "rtc_123"),
        (None, None),
        ("", None),
        ("/v1/realtime/calls", None),
        ("/v1/realtime/calls/", None),
        ("/v1/realtime/calls/rtc_1%2F..", None),
        ("/v1/realtime/calls/..", None),
        ("/v1/other/rtc_123", None),
        ("http://[", None),
        ("/v1/realtime/calls/" + "a" * 129, None),
    ],
)
async def test_the_call_id_is_the_last_segment_of_location(monkeypatch, location, expected):
    _upstream(monkeypatch, 201, {"Location": location} if location is not None else {})

    negotiation = await OpenAIRealtimeProvider().negotiate(offer="v=0", session_config="{}", session_id="s1")

    assert negotiation.call_id == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 204, 404, 410])
async def test_the_hangup_request_and_the_answers_that_mean_over(monkeypatch, status):
    request = _upstream(monkeypatch, status)

    await OpenAIRealtimeProvider().end_call("rtc_123")

    method, url = request.call_args.args
    assert method == "POST" and url == OpenAIRealtimeProvider._url() + "/rtc_123/hangup"
    assert request.call_args.kwargs["headers"] == {"Authorization": "Bearer sk-test-key"}
    assert request.call_args.kwargs["guard_egress"] is EGRESS_POLICY
    assert request.call_args.kwargs["allow_redirects"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("status, warnings", [(200, 0), (204, 0), (404, 1), (410, 1)])
async def test_a_call_the_provider_does_not_know_is_said_in_the_log(monkeypatch, status, warnings):
    _upstream(monkeypatch, status)
    warning = MagicMock()
    monkeypatch.setattr(openai_provider.logger, "warning", warning)

    await OpenAIRealtimeProvider().end_call("rtc_123")

    assert [call.args[1:] for call in warning.call_args_list] == [("rtc_123", status)] * warnings


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 401, 500])
async def test_any_other_answer_is_a_failure(monkeypatch, status):
    _upstream(monkeypatch, status)

    with pytest.raises(RealtimeProviderError):
        await OpenAIRealtimeProvider().end_call("rtc_123")


@pytest.mark.asyncio
@pytest.mark.parametrize("call_id", ["", "../x", "a/b", "a?b", "a" * 129])
async def test_a_malformed_id_is_never_sent(monkeypatch, call_id):
    request = _upstream(monkeypatch, 200)

    with pytest.raises(RealtimeProviderError):
        await OpenAIRealtimeProvider().end_call(call_id)

    request.assert_not_called()
