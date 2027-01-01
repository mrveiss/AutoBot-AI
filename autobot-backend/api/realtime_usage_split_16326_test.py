# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``response_done`` passes the provider's token split on, and marks usage that came without one (#16326)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.realtime_session import ResponseDoneRequest, _record_usage, _token_kinds, router
from api.user_management.dependencies import get_current_user
from tests.helpers._voice_realtime_fakes import (
    FakeRedis,
    bare_telemetry,
    calls_over_fake_redis,
    make_record,
    realtime_price,
)

_SPLIT = {"audio_input_tokens": 30, "audio_output_tokens": 15, "cached_audio_tokens": 0}


def test_a_whole_split_is_recorded_as_sent():
    body = ResponseDoneRequest(input_tokens=40, output_tokens=20, **_SPLIT)
    assert _token_kinds(body) == _SPLIT


@pytest.mark.parametrize("missing", list(_SPLIT))
def test_a_split_with_a_count_missing_marks_every_token_unsplit(missing):
    body = ResponseDoneRequest(input_tokens=40, output_tokens=20, **{**_SPLIT, missing: None})
    assert _token_kinds(body) == {"unsplit_tokens": 60}


_UNREADABLE = [
    {"input_tokens": None},
    {"output_tokens": -1},
    {"cached_input_tokens": None},
    {"audio_output_tokens": -1},
    {"audio_in_s": None},
    {"input_tokens": "many"},
]


@pytest.mark.parametrize("bad", _UNREADABLE, ids=[json.dumps(b) for b in _UNREADABLE])
def test_a_report_with_a_count_that_cannot_be_read_is_taken_as_one_without_usage(bad):
    report = {"input_tokens": 40, "output_tokens": 20, **_SPLIT, **bad}

    assert _token_kinds(ResponseDoneRequest(**report, status="completed")) == {"unsplit_tokens": 1}
    assert _token_kinds(ResponseDoneRequest(**report, status="cancelled")) == {"unmeasured_replies": 1}


@pytest.mark.parametrize("seconds", ["audio_in_s", "audio_out_s"])
def test_audio_seconds_with_no_audio_tokens_cannot_be_priced(seconds):
    report = {"input_tokens": 40, "output_tokens": 20, **dict.fromkeys(_SPLIT, 0), seconds: 2.0}

    assert _token_kinds(ResponseDoneRequest(**report)) == {"unsplit_tokens": 60}


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"input_tokens": 40, **_SPLIT},
        {"input_tokens": 10, "output_tokens": 20, **_SPLIT},
        {"input_tokens": 40, "output_tokens": 5, **_SPLIT},
        {"input_tokens": 40, "output_tokens": 20, **_SPLIT, "cached_audio_tokens": 8},
        {"input_tokens": 40, "output_tokens": 20, "cached_input_tokens": 20, **_SPLIT},
    ],
    ids=["empty", "no-output-total", "audio-over-input", "audio-over-output", "cached-audio-over-cached", "overlap"],
)
def test_a_report_that_cannot_be_priced_as_sent_is_never_free(report):
    assert _token_kinds(ResponseDoneRequest(**report))["unsplit_tokens"] >= 1


def test_a_report_of_nothing_used_that_states_so_is_read_as_sent():
    nothing = dict.fromkeys(_SPLIT, 0)
    assert _token_kinds(ResponseDoneRequest(input_tokens=0, output_tokens=0, **nothing)) == nothing


@pytest.mark.parametrize("status", ["cancelled", "failed", "incomplete"])
def test_an_unfinished_reply_with_no_usage_is_counted_as_not_measured(status):
    assert _token_kinds(ResponseDoneRequest(status=status)) == {"unmeasured_replies": 1}


@pytest.mark.parametrize("status", ["completed", None, "something_new"])
def test_any_other_reply_with_no_usage_has_an_unknown_cost(status):
    assert _token_kinds(ResponseDoneRequest(status=status)) == {"unsplit_tokens": 1}


@pytest.mark.parametrize("status", ["completed", "cancelled", "failed", "incomplete"])
def test_usage_with_a_whole_split_is_priced_whatever_the_status(status):
    stated = ResponseDoneRequest(input_tokens=40, output_tokens=20, status=status, **_SPLIT)

    assert _token_kinds(stated) == _SPLIT


_UNPRICEABLE = [
    {"input_tokens": 0, "output_tokens": 0},
    {"input_tokens": 40, "output_tokens": 20},
    {"input_tokens": 40, **_SPLIT},
    {"input_tokens": 10, "output_tokens": 20, **_SPLIT},
]
_UNPRICEABLE_IDS = ["zero", "no-split", "one-total", "does-not-add-up"]


@pytest.mark.parametrize("status", ["cancelled", "failed", "incomplete"])
@pytest.mark.parametrize("usage", _UNPRICEABLE, ids=_UNPRICEABLE_IDS)
def test_an_unfinished_reply_never_ends_the_call(status, usage):
    assert _token_kinds(ResponseDoneRequest(status=status, **usage)) == {"unmeasured_replies": 1}


@pytest.mark.parametrize("usage", _UNPRICEABLE, ids=_UNPRICEABLE_IDS)
def test_a_completed_reply_with_the_same_usage_has_an_unknown_cost(usage):
    assert _token_kinds(ResponseDoneRequest(status="completed", **usage))["unsplit_tokens"] >= 1


@pytest.mark.asyncio
async def test_a_reply_that_is_not_measured_adds_no_counts_to_the_session():
    telemetry = AsyncMock()
    body = ResponseDoneRequest(input_tokens=40, output_tokens=20, status="cancelled")

    await _record_usage(telemetry, "s1", body)

    telemetry.record_response_done.assert_awaited_once_with(session_id="s1", unmeasured_replies=1)


@pytest.fixture
def call(monkeypatch):
    """A priced session in a shared store, and the endpoint that takes its usage reports."""
    monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": True})
    calls_over_fake_redis(monkeypatch)
    server = FakeRedis()
    telemetry = bare_telemetry(server)
    telemetry._prom = MagicMock()
    record = make_record(session_id="s1", user_id="alice", price=realtime_price().to_dict())
    server.stored["voice_realtime_session:s1"] = json.dumps(record.to_dict())
    monkeypatch.setattr("services.voice_realtime_telemetry.get_voice_realtime_telemetry", lambda: telemetry)
    app = FastAPI()
    app.include_router(router, prefix="/api/voice/realtime")
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "alice", "role": "user"}
    client = TestClient(app)

    def report(body):
        return client.post("/api/voice/realtime/session/s1/response_done", json=body)

    return report, telemetry, lambda: json.loads(server.stored["voice_realtime_session:s1"])


def test_an_unfinished_reply_with_no_usage_lets_the_call_go_on(call):
    report, _, stored = call

    assert report({"status": "cancelled"}).json() == {"status": "ok"}
    assert stored()["ended_at"] is None and stored()["unmeasured_replies"] == 1


def test_an_unfinished_reply_whose_usage_reaches_the_cap_still_ends_the_call(call):
    report, _, stored = call
    spent = {"input_tokens": 0, "output_tokens": 100_000, **dict.fromkeys(_SPLIT, 0), "audio_output_tokens": 100_000}

    assert report({**spent, "status": "cancelled"}).json()["reason"] == "cost_cap"
    assert stored()["ended_at"]


def test_a_report_that_cannot_be_read_is_recorded_not_refused(call):
    report, _, stored = call

    response = report({"input_tokens": None, "output_tokens": -1, "status": "completed"})

    assert response.json()["reason"] == "cost_unknown"
    assert stored()["unsplit_tokens"] == 1


@pytest.mark.parametrize("body", [[], "usage", 5])
def test_a_body_that_is_not_a_report_is_refused(call, body):
    report, _, stored = call

    assert report(body).status_code == 422
    assert stored()["ended_at"] is None


def test_a_report_that_cannot_be_saved_ends_the_call_as_cost_unknown(call, monkeypatch):
    report, _, _ = call
    failing = AsyncMock(side_effect=ConnectionError("down"))
    monkeypatch.setattr("services.voice_realtime_telemetry.update_in_redis", failing)

    assert report({"status": "completed"}).json()["reason"] == "cost_unknown"


@pytest.mark.asyncio
async def test_a_late_report_for_a_finished_session_updates_its_cost(call):
    _, telemetry, stored = call
    await telemetry.session_end("s1")
    assert stored()["estimated_cost_usd"] == 0.0

    await telemetry.record_response_done("s1", output_tokens=1_000, audio_output_tokens=1_000)
    assert stored()["estimated_cost_usd"] > 0

    await telemetry.record_response_done("s1", unmeasured_replies=1)
    assert stored()["estimated_cost_usd"] is None


def test_a_reply_that_could_not_be_measured_leaves_an_open_call_with_an_unknown_cost(call):
    report, _, stored = call

    report({"status": "cancelled"})

    assert stored()["ended_at"] is None and stored()["estimated_cost_usd"] is None


@pytest.mark.asyncio
async def test_measured_replies_are_costed_as_they_arrive_and_the_end_does_not_count_them_again(call):
    _, telemetry, stored = call
    reply = {"output_tokens": 1_000, "audio_output_tokens": 1_000}  # $0.064 at 64 per million

    await telemetry.record_response_done("s1", **reply)
    await telemetry.record_response_done("s1", **reply)
    assert stored()["ended_at"] is None and stored()["estimated_cost_usd"] == pytest.approx(0.128)

    await telemetry.session_end("s1")
    assert stored()["estimated_cost_usd"] == pytest.approx(0.128)


@pytest.mark.asyncio
async def test_a_call_that_has_reported_nothing_has_an_unknown_cost(call):
    _, telemetry, _ = call

    await telemetry.session_start("s2", user_id="alice", price=realtime_price().to_dict())
    assert (await telemetry.get_session("s2")).estimated_cost_usd is None

    await telemetry.record_tool_call("s2", tool="search")
    assert (await telemetry.get_session("s2")).estimated_cost_usd is None


@pytest.mark.asyncio
async def test_an_open_call_saved_with_a_zero_cost_is_read_as_unknown(call):
    _, telemetry, _ = call  # the fixture's record is such a one: open, and stored as 0.0

    assert (await telemetry.get_session("s1")).estimated_cost_usd is None
