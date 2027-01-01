# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A session's slot stays its own from the moment it is taken (#22986).

The leases expire by a clock that only the renewal loop moves, so nothing here waits for real time.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.websockets import WebSocketState

from services import voice_audio_limits as limits
from services import voice_audio_partials, voice_audio_session
from voice_processing import speech_stream
from voice_processing.providers import selection

START = {"type": "start", "sample_rate": 16000, "encoding": "pcm_s16le", "channels": 1}
#: Several slot lifetimes.
LONG = 200


class _Clock:
    now = 0.0

    def monotonic(self) -> float:
        return self.now

    async def pause(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)

    async def reaches(self, moment: float) -> None:
        for _turn in range(100_000):
            if self.now >= moment:
                return
            await asyncio.sleep(0)
        raise AssertionError(f"nothing renews the slot: the clock stands at {self.now}")


class _Socket:
    """A page that says ``start`` late, then stays a long while, then leaves: each only once renewals go on."""

    client_state = WebSocketState.CONNECTED

    def __init__(self, clock: _Clock) -> None:
        self.clock, self.sent, self.closed, self._turn = clock, [], None, 0

    async def receive(self) -> dict:
        self._turn += 1
        await self.clock.reaches(self.clock.now + LONG)  # from now: open() and run() each wait
        if self._turn == 1:
            return {"type": "websocket.receive", "text": json.dumps(START)}
        return {"type": "websocket.disconnect", "code": 1000}

    async def send_json(self, data: dict) -> None:
        self.sent.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = code


@pytest.mark.asyncio
async def test_the_slot_is_renewed_while_the_session_opens_and_while_it_runs(monkeypatch):
    clock, expiry = _Clock(), {}

    class _Lease:
        def __init__(self, key, *, ttl_ms, **_unused) -> None:
            self.key, self.ttl, self.held = key, ttl_ms / 1000, False

        async def hold_or_refresh(self):
            alive = expiry.get(self.key, 0) > clock.now
            if alive != self.held:
                return False  # another's, or lapsed while this worker held it
            expiry[self.key], self.held = clock.now + self.ttl, True
            return True

        async def release(self) -> None:
            expiry.pop(self.key, None)

    monkeypatch.setattr(limits, "LeaderLease", _Lease)
    monkeypatch.setattr(limits, "time", SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(limits, "_open_sessions", 0)
    monkeypatch.setattr(voice_audio_session, "_pause", clock.pause)
    monkeypatch.setattr(voice_audio_partials, "_open_guessers", set())
    monkeypatch.setattr(selection, "recognition_choice", lambda: selection.LOCAL)
    monkeypatch.setattr(speech_stream, "open_live_segmenter", AsyncMock(return_value=SimpleNamespace()))
    socket = _Socket(clock)
    served = await voice_audio_session.serve_audio(socket, "u", AsyncMock(), AsyncMock(return_value=None))
    assert [message["type"] for message in socket.sent] == ["ready"]
    assert (served["code"], socket.closed) == ("", None)
    assert clock.now >= 2 * LONG and expiry == {}
