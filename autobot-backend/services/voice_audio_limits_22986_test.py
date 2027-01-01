# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The rate of live audio, and the places a session takes (#22986)."""

import asyncio
from types import SimpleNamespace

import pytest

from services import voice_audio_limits as limits
from services.voice_audio_protocol import BUSY, TOO_MANY, UNAVAILABLE


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class _Leases:
    """``LeaderLease`` over a dict; ``answer`` overrides what Redis says."""

    held: dict = {}
    answer: list = []

    def __init__(self, key, *, worker_id, **_unused) -> None:
        self.key, self.worker_id = key, worker_id

    async def hold_or_refresh(self):
        if self.answer:
            if isinstance(self.answer[0], Exception):
                raise self.answer[0]
            return self.answer[0]
        return self.held.setdefault(self.key, self.worker_id) == self.worker_id

    async def release(self) -> None:
        if self.held.get(self.key) == self.worker_id:
            del self.held[self.key]


@pytest.fixture(name="clock", autouse=True)
def _clock(monkeypatch):
    clock = _Clock()
    _Leases.held, _Leases.answer = {}, []
    monkeypatch.setattr(limits, "time", SimpleNamespace(monotonic=clock))  # not the event loop's clock
    monkeypatch.setattr(limits, "LeaderLease", _Leases)
    monkeypatch.setattr(limits, "_open_sessions", 0)
    monkeypatch.setattr(limits, "_recognitions", {})
    return clock


def test_a_burst_is_taken_and_then_audio_keeps_to_the_rate(clock):
    rate = limits.Allowance(limits.RATE_FACTOR, limits.BURST_SECONDS)
    assert rate.admits(limits.BURST_SECONDS)
    assert not rate.admits(1.0)
    clock.now += 1.0
    assert rate.admits(limits.RATE_FACTOR)
    assert not rate.admits(0.5)


@pytest.mark.asyncio
async def test_a_user_has_so_many_places_and_gets_one_back():
    first, second, third = (limits.SessionSlot("u") for _ in range(3))
    assert await first.take() is None and await second.take() is None
    assert await third.take() == TOO_MANY
    await third.release()
    await first.release()
    assert await limits.SessionSlot("u").take() is None


@pytest.mark.asyncio
async def test_a_place_whose_time_ran_out_is_free_again():
    assert await limits.SessionSlot("u").take() is None and await limits.SessionSlot("u").take() is None
    _Leases.held.clear()  # Redis dropped the keys of a worker that died
    assert await limits.SessionSlot("u").take() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [None, ConnectionError("down")])
async def test_without_an_answer_from_redis_no_session_opens(answer):
    _Leases.answer = [answer]
    slot = limits.SessionSlot("u")
    assert await slot.take() == UNAVAILABLE
    await slot.release()
    assert limits._open_sessions == 0


@pytest.mark.asyncio
async def test_a_worker_serves_so_many_sessions(monkeypatch):
    monkeypatch.setattr(limits, "SESSIONS_PER_WORKER", 1)
    first, second = limits.SessionSlot("a"), limits.SessionSlot("b")
    assert await first.take() is None
    assert await second.take() == BUSY
    await second.release()
    await first.release()
    await first.release()
    assert limits._open_sessions == 0


@pytest.mark.asyncio
async def test_no_answer_is_borne_until_the_place_may_have_lapsed(clock):
    slot = limits.SessionSlot("u")
    assert await slot.take() is None
    _Leases.answer = [None]
    assert await slot.beat() is None
    clock.now += limits.SLOT_TTL_SECONDS
    assert await slot.beat() == UNAVAILABLE
    _Leases.answer = [False]
    assert await slot.beat() == TOO_MANY


@pytest.mark.parametrize(("heartbeat", "ttl", "used"), [(10, 30, 10), (10, 5, 5 / 3), (1, 30, 1)])
def test_a_slot_is_renewed_well_within_its_lifetime(monkeypatch, heartbeat, ttl, used):
    monkeypatch.setattr(limits, "HEARTBEAT_SECONDS", heartbeat)
    monkeypatch.setattr(limits, "SLOT_TTL_SECONDS", ttl)
    assert limits.renewal_seconds() == used


async def _waiting(release: asyncio.Event, **how) -> asyncio.Task:
    caller = asyncio.create_task(limits.run_recognition(release.wait, **how))
    await asyncio.sleep(0)
    return caller


async def _cancel(caller: asyncio.Task) -> None:
    caller.cancel()
    await asyncio.gather(caller, return_exceptions=True)
    for _turn in range(3):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_place_is_held_until_the_work_ends_not_the_wait(monkeypatch):
    monkeypatch.setattr(limits, "RECOGNITIONS_PER_WORKER", 1)
    release = asyncio.Event()
    await _cancel(await _waiting(release, stops_with_caller=False))  # the page left; the thread goes on
    with pytest.raises(limits.RecognitionsFull):
        await limits.run_recognition(release.wait, stops_with_caller=False)
    release.set()
    for _turn in range(3):
        await asyncio.sleep(0)
    assert await limits.run_recognition(release.wait, stops_with_caller=False) is True


@pytest.mark.asyncio
async def test_a_request_to_a_provider_stops_with_its_caller():
    await _cancel(await _waiting(asyncio.Event(), stops_with_caller=True))
    assert limits._recognitions == {}


@pytest.mark.asyncio
async def test_a_guess_never_takes_the_last_place(monkeypatch):
    monkeypatch.setattr(limits, "RECOGNITIONS_PER_WORKER", 2)
    release = asyncio.Event()
    guessing = await _waiting(release, stops_with_caller=False, guess=True)
    assert limits.partial_in_flight()
    with pytest.raises(limits.RecognitionsFull):
        await limits.run_recognition(release.wait, stops_with_caller=False, guess=True)
    release.set()
    assert await guessing is True
    assert await limits.run_recognition(release.wait, stops_with_caller=False) is True
