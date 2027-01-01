# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Calls in progress: recorded or not handed out, ended at their deadline, once, and retried when that fails."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.voice_realtime_calls import TIME_LIMIT_REASON, CallNotRecorded, VoiceRealtimeCalls
from services.voice_realtime_telemetry import DisconnectReason
from tests.helpers._voice_realtime_fakes import FakeCallRedis, bare_telemetry, make_record

_LIMIT = 60
_RECORD = "voice_realtime_call:s1"
_CLAIM = "voice_realtime_call_claim:s1"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def provider(monkeypatch):
    fake = MagicMock(end_call=AsyncMock())
    monkeypatch.setattr("services.voice_realtime_calls.get_provider_by_id", lambda _id: fake)
    return fake


@pytest.fixture(autouse=True)
def telemetry_redis(monkeypatch):
    """The real usage-record service over its own fake Redis."""
    redis = FakeCallRedis()
    telemetry = bare_telemetry(redis)
    monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": True})
    monkeypatch.setattr("services.voice_realtime_telemetry.get_voice_realtime_telemetry", lambda: telemetry)
    return redis


def _calls(redis, clock, max_seconds: int = _LIMIT) -> VoiceRealtimeCalls:
    async def client(database="main"):
        return redis

    return VoiceRealtimeCalls(client_factory=client, max_seconds=max_seconds, clock=clock)


async def _registered(redis, clock, **kwargs) -> VoiceRealtimeCalls:
    calls = _calls(redis, clock, **kwargs)
    await calls.register("s1", "openai", "rtc_1", "alice")
    return calls


@pytest.mark.asyncio
async def test_a_recorded_call_has_a_deadline_and_outlives_it(provider):
    redis, clock = FakeCallRedis(), _Clock()
    await _registered(redis, clock)

    assert redis.due == {"s1": clock.now + _LIMIT}
    assert redis.ttls[_RECORD] > _LIMIT + 3600
    entry = json.loads(redis.stored[_RECORD])
    assert set(entry) == {"session_id", "provider_id", "call_id", "owner_id", "deadline", "attempts", "ended_reason"}


@pytest.mark.asyncio
async def test_a_call_with_no_id_is_not_recorded(provider):
    redis = FakeCallRedis()
    with pytest.raises(CallNotRecorded):
        await _calls(redis, _Clock()).register("s1", "openai", None, "alice")
    assert not redis.stored and not redis.due


@pytest.mark.asyncio
@pytest.mark.parametrize("client", [None, ConnectionError("down")], ids=["no client", "error"])
async def test_a_call_that_cannot_be_recorded_is_hung_up(provider, client):
    factory = AsyncMock(return_value=None) if client is None else AsyncMock(side_effect=client)
    calls = VoiceRealtimeCalls(client_factory=factory, max_seconds=_LIMIT)

    with pytest.raises(CallNotRecorded):
        await calls.register("s1", "openai", "rtc_1", "alice")

    provider.end_call.assert_awaited_once_with("rtc_1")


@pytest.mark.asyncio
async def test_nothing_is_ended_before_its_deadline(provider):
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    clock.now += _LIMIT - 1

    await calls.sweep()

    provider.end_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_two_sweepers_end_an_expired_call_once(provider):
    redis, clock = FakeCallRedis(), _Clock()
    first = await _registered(redis, clock)
    second = _calls(redis, clock)

    async def slow_hangup(_call_id):
        await asyncio.sleep(0.01)

    provider.end_call.side_effect = slow_hangup
    clock.now += _LIMIT

    await asyncio.gather(first.sweep(), second.sweep())

    provider.end_call.assert_awaited_once_with("rtc_1")
    assert set(redis.stored) == {_RECORD} and not redis.due  # the entry that says why it ended


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -5])
async def test_a_limit_of_zero_or_less_is_due_at_once(provider, limit):
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock, max_seconds=limit)

    await calls.sweep()

    provider.end_call.assert_awaited_once_with("rtc_1")
    assert redis.ttls[_RECORD] > 0


@pytest.mark.asyncio
async def test_a_failed_hangup_is_retried_with_a_growing_delay(provider, caplog):
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    provider.end_call.side_effect = [RuntimeError("no"), RuntimeError("no"), None]
    clock.now += _LIMIT

    await calls.sweep()
    first_wait = redis.due["s1"] - clock.now
    await calls.sweep()  # not due yet
    assert provider.end_call.await_count == 1
    clock.now = redis.due["s1"]
    await calls.sweep()
    assert redis.due["s1"] - clock.now > first_wait > 0
    clock.now = redis.due["s1"]
    await calls.sweep()

    assert provider.end_call.await_count == 3
    assert "hang-up failed session_id=s1" in caplog.text
    assert set(redis.stored) == {_RECORD} and not redis.due


@pytest.mark.asyncio
async def test_a_call_claimed_by_a_dead_worker_is_taken_up_once_the_claim_lapses(provider):
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    redis.stored[_CLAIM] = "worker-that-died"
    clock.now += _LIMIT

    await calls.sweep()
    provider.end_call.assert_not_awaited()
    assert "s1" in redis.due and _RECORD in redis.stored

    del redis.stored[_CLAIM]  # the claim's expiry
    await calls.sweep()
    provider.end_call.assert_awaited_once_with("rtc_1")


@pytest.mark.asyncio
async def test_a_restarted_worker_ends_what_an_earlier_one_recorded(provider):
    redis, clock = FakeCallRedis(), _Clock()
    await _registered(redis, clock)
    clock.now += _LIMIT

    await _calls(redis, clock).sweep()

    provider.end_call.assert_awaited_once_with("rtc_1")


@pytest.mark.asyncio
async def test_the_owner_ends_their_call_at_once(provider):
    redis = FakeCallRedis()
    calls = await _registered(redis, _Clock())

    await calls.end_for("s1", "alice")

    provider.end_call.assert_awaited_once_with("rtc_1")
    assert not redis.stored and not redis.due


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["bob", None])
async def test_nobody_else_ends_it(provider, caller):
    redis = FakeCallRedis()
    calls = await _registered(redis, _Clock())

    await calls.end_for("s1", caller)

    provider.end_call.assert_not_awaited()
    assert "s1" in redis.due


@pytest.mark.asyncio
async def test_an_end_request_that_fails_is_left_to_the_sweep(provider):
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    provider.end_call.side_effect = [RuntimeError("no"), None]

    await calls.end_for("s1", "alice")
    clock.now = redis.due["s1"]
    await calls.sweep()

    assert provider.end_call.await_count == 2 and not redis.due


def _usage_record(redis, **fields) -> None:
    record = make_record(session_id="s1", user_id="alice", **fields)
    redis.stored["voice_realtime_session:s1"] = json.dumps(record.to_dict())


@pytest.mark.asyncio
async def test_an_end_at_the_time_limit_is_recorded(provider, telemetry_redis):
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    _usage_record(telemetry_redis)
    clock.now += _LIMIT

    await calls.sweep()

    record = json.loads(telemetry_redis.stored["voice_realtime_session:s1"])
    assert record["ended_at"] and record["disconnect_reason"] == "duration_cap"


@pytest.mark.asyncio
async def test_without_telemetry_consent_the_call_is_still_ended_and_nothing_is_written(
    provider, telemetry_redis, monkeypatch
):
    monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": False})
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    clock.now += _LIMIT

    await calls.sweep()

    provider.end_call.assert_awaited_once_with("rtc_1")
    assert not telemetry_redis.stored


async def _ended_at_the_limit(provider) -> tuple[FakeCallRedis, _Clock]:
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    clock.now += _LIMIT
    await calls.sweep()
    return redis, clock


def test_the_kept_code_is_the_usage_records_one():
    assert TIME_LIMIT_REASON == DisconnectReason.DURATION_CAP.value


@pytest.mark.asyncio
async def test_another_worker_tells_the_owner_the_time_limit_ended_the_call(provider):
    redis, clock = await _ended_at_the_limit(provider)

    assert await _calls(redis, clock).ended_reason("s1", "alice") == "duration_cap"
    assert 0 < redis.ttls[_RECORD] <= 86400


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id,caller", [("s1", "bob"), ("s1", None), ("nobody", "alice")])
async def test_anyone_else_and_an_unknown_session_learn_nothing(provider, session_id, caller):
    redis, clock = await _ended_at_the_limit(provider)

    assert await _calls(redis, clock).ended_reason(session_id, caller) is None


@pytest.mark.asyncio
async def test_the_reason_is_kept_without_telemetry_consent(provider, telemetry_redis, monkeypatch):
    monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": False})
    redis, clock = await _ended_at_the_limit(provider)

    assert await _calls(redis, clock).ended_reason("s1", "alice") == "duration_cap"
    assert not telemetry_redis.stored


@pytest.mark.asyncio
async def test_the_reason_can_be_read_while_the_hang_up_is_still_running(provider):
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    seen = []

    async def hangup(_call_id):
        seen.append(await calls.ended_reason("s1", "alice"))

    provider.end_call.side_effect = hangup
    clock.now += _LIMIT

    await calls.sweep()

    assert seen == ["duration_cap"]


@pytest.mark.asyncio
async def test_a_call_that_could_not_be_ended_has_no_reason(provider):
    redis, clock = FakeCallRedis(), _Clock()
    calls = await _registered(redis, clock)
    provider.end_call.side_effect = RuntimeError("no")
    clock.now += _LIMIT

    await calls.sweep()

    assert await calls.ended_reason("s1", "alice") is None


@pytest.mark.asyncio
async def test_a_call_ended_before_its_limit_has_no_reason(provider):
    redis = FakeCallRedis()
    calls = await _registered(redis, _Clock())

    await calls.end_for("s1", "alice")

    assert await calls.ended_reason("s1", "alice") is None


@pytest.mark.asyncio
async def test_the_owners_end_request_leaves_the_reason(provider):
    redis, clock = await _ended_at_the_limit(provider)
    calls = _calls(redis, clock)

    await calls.end_for("s1", "alice")

    assert await calls.ended_reason("s1", "alice") == "duration_cap"
    provider.end_call.assert_awaited_once_with("rtc_1")


@pytest.mark.asyncio
async def test_an_unreadable_redis_gives_no_reason():
    calls = VoiceRealtimeCalls(client_factory=AsyncMock(side_effect=ConnectionError("down")), max_seconds=_LIMIT)

    assert await calls.ended_reason("s1", "alice") is None
