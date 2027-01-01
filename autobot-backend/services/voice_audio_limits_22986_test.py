# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The rate of live audio, and the places a session takes (#22986)."""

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
    return clock


def test_a_burst_is_taken_and_then_audio_keeps_to_the_rate(clock):
    rate = limits.AudioRate()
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
