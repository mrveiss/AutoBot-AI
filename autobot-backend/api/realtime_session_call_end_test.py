# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The realtime routes record a call before handing it out, and end it on an end request or a cap breach."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.realtime_session import router
from api.user_management.dependencies import get_current_user
from tests.helpers._voice_realtime_fakes import FakeCallRedis, bare_telemetry, calls_over_fake_redis, realtime_price

_BASE = "/api/voice/realtime"


@pytest.fixture
def provider(monkeypatch):
    negotiation = MagicMock(answer=b"answer", media_type="application/sdp", headers={}, call_id="rtc_1")
    fake = MagicMock(provider_id="openai", negotiate=AsyncMock(return_value=negotiation), end_call=AsyncMock())
    monkeypatch.setattr("api.realtime_session.get_active_realtime_provider", lambda: fake)
    monkeypatch.setattr("api.realtime_session._session_tools", AsyncMock(return_value=[]))
    monkeypatch.setattr("api.realtime_session.complete_price", AsyncMock(return_value=realtime_price()))
    monkeypatch.setattr("services.voice_realtime_calls.get_provider_by_id", lambda _id: fake)
    return fake


@pytest.fixture
def usage_redis(monkeypatch):
    redis = FakeCallRedis()
    telemetry = bare_telemetry(redis, max_cost=0.0)
    monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": True})
    monkeypatch.setattr("services.voice_realtime_telemetry.get_voice_realtime_telemetry", lambda: telemetry)
    return redis


def _client(user_id: str) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix=_BASE)
    app.dependency_overrides[get_current_user] = lambda: {"user_id": user_id, "role": "user"}
    return TestClient(app)


def _post(user_id: str, path: str, **kwargs):
    return _client(user_id).post(f"{_BASE}{path}", **kwargs)


def _end_reason(user_id: str, session_id: str) -> dict:
    response = _client(user_id).get(f"{_BASE}/session/{session_id}/end_reason")
    assert response.status_code == 200
    return response.json()


def _start():
    return _post("alice", "/session", data={"sdp": "v=0", "provider": "openai"})


def test_the_call_is_recorded_before_the_answer_is_returned(monkeypatch, provider, usage_redis):
    _, redis = calls_over_fake_redis(monkeypatch)

    response = _start()

    session_id = response.headers["x-realtime-session-id"]
    entry = json.loads(redis.stored[f"voice_realtime_call:{session_id}"])
    assert (entry["call_id"], entry["owner_id"]) == ("rtc_1", "alice")
    assert "rtc_1" not in response.text and "rtc_1" not in str(response.headers)


def test_a_call_with_no_id_is_not_handed_out(monkeypatch, provider, usage_redis):
    calls_over_fake_redis(monkeypatch)
    provider.negotiate.return_value.call_id = None

    response = _start()

    assert response.status_code == 503 and b"answer" not in response.content
    assert not usage_redis.stored


def test_a_call_that_cannot_be_recorded_is_hung_up_and_not_handed_out(monkeypatch, provider, usage_redis):
    calls, _ = calls_over_fake_redis(monkeypatch)
    calls._client_factory = AsyncMock(return_value=None)

    response = _start()

    assert response.status_code == 503 and b"answer" not in response.content
    provider.end_call.assert_awaited_once_with("rtc_1")


@pytest.mark.parametrize("usage_record", [True, False], ids=["with a usage record", "without one"])
def test_an_end_request_hangs_up_the_callers_own_call_only(monkeypatch, provider, usage_redis, usage_record):
    calls_over_fake_redis(monkeypatch)
    session_id = _start().headers["x-realtime-session-id"]
    if not usage_record:  # then any caller may write to the session, but only the owner's request hangs up
        from services.voice_realtime_telemetry import get_voice_realtime_telemetry

        usage_redis.stored.clear()
        get_voice_realtime_telemetry()._in_memory_sessions.clear()

    with patch.object(provider, "end_call", AsyncMock()) as end_call:
        _post("bob", f"/session/{session_id}/end", json={"reason": "normal"})
        end_call.assert_not_awaited()
        _post("alice", f"/session/{session_id}/end", json={"reason": "normal"})

    end_call.assert_awaited_once_with("rtc_1")


def test_a_cap_breach_hangs_up(monkeypatch, provider, usage_redis):
    _, redis = calls_over_fake_redis(monkeypatch)
    session_id = _start().headers["x-realtime-session-id"]

    response = _post("alice", f"/session/{session_id}/response_done", json={"input_tokens": 1})

    assert response.json()["status"] == "cap_breach"
    provider.end_call.assert_awaited_once_with("rtc_1")
    assert not redis.due


def _ended_at_the_limit(monkeypatch) -> str:
    """Alice's call, ended by her own request once its time limit has passed."""
    calls_over_fake_redis(monkeypatch, max_seconds=0)
    session_id = _start().headers["x-realtime-session-id"]
    _post("alice", f"/session/{session_id}/end", json={"reason": "error"})
    return session_id


def test_only_the_owner_reads_that_the_time_limit_ended_the_call(monkeypatch, provider, usage_redis):
    session_id = _ended_at_the_limit(monkeypatch)

    assert _end_reason("alice", session_id) == {"reason": "duration_cap"}
    assert _end_reason("bob", session_id) == {"reason": None}
    assert _end_reason("bob", "no-such-session") == {"reason": None}


def test_a_call_still_within_its_limit_has_no_end_reason(monkeypatch, provider, usage_redis):
    calls_over_fake_redis(monkeypatch)
    session_id = _start().headers["x-realtime-session-id"]

    assert _end_reason("alice", session_id) == {"reason": None}


def test_a_later_error_report_does_not_replace_the_time_limit_in_the_usage_record(monkeypatch, provider, usage_redis):
    calls, redis = calls_over_fake_redis(monkeypatch)
    session_id = _start().headers["x-realtime-session-id"]
    key = f"voice_realtime_call:{session_id}"
    redis.stored[key] = json.dumps(json.loads(redis.stored[key]) | {"ended_reason": "duration_cap"})

    _post("alice", f"/session/{session_id}/end", json={"reason": "error"})

    record = json.loads(usage_redis.stored[f"voice_realtime_session:{session_id}"])
    assert record["disconnect_reason"] == "duration_cap"
