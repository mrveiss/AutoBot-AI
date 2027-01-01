# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Partials: when one is made, by what, and when it is dropped (#22986)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import voice
from media.audio import pipeline
from services import voice_audio_partials as partials
from voice_processing import by_choice
from voice_processing.providers import selection


class _Channel:
    def __init__(self) -> None:
        self.sent: list = []

    async def send(self, payload, still=None) -> None:
        if still is None or still():
            self.sent.append(payload)


class _Segmenter:
    utterance = 1
    seconds = 2.0

    def audio(self) -> bytes:
        return b"\x00\x00"


@pytest.fixture(autouse=True)
def _alone(monkeypatch):
    monkeypatch.setattr(partials, "_open_guessers", set())
    monkeypatch.setattr(partials, "_guessing", False)
    monkeypatch.setattr(partials.limits, "_recognitions", {})
    monkeypatch.setattr(partials, "PARTIAL_INTERVAL_SECONDS", 1.5)


def _guesser(guess=None, local: bool = True):
    channel, segmenter = _Channel(), _Segmenter()
    guess = guess or AsyncMock(return_value={"text": "so far"})
    return partials.PartialGuesses(channel, segmenter, guess, local=local), channel, segmenter, guess


async def _settle(guesser) -> None:
    if guesser._task is not None:
        await guesser._task
        await asyncio.sleep(0)  # the done callback


@pytest.mark.asyncio
async def test_each_partial_of_an_utterance_has_a_higher_revision():
    guesser, channel, segmenter, _guess = _guesser()
    for segmenter.seconds in (1.0, 2.0, 2.5, 4.0):  # due at 1.5, then 1.5 s after the last
        guesser.consider()
        await _settle(guesser)
    assert [(m["utterance"], m["revision"], m["text"]) for m in channel.sent] == [(1, 1, "so far"), (1, 2, "so far")]


@pytest.mark.asyncio
@pytest.mark.parametrize("finals_elsewhere", [0, 1])
async def test_none_starts_while_any_session_has_a_final_waiting(finals_elsewhere):
    guesser, _channel, _segmenter, guess = _guesser()
    _guesser()[0].finals_waiting = finals_elsewhere
    guesser.consider()
    await _settle(guesser)
    assert guess.await_count == 1 - finals_elsewhere


@pytest.mark.asyncio
async def test_one_runs_at_a_time_and_a_late_one_is_dropped():
    release = asyncio.Event()

    async def slow(_audio):
        await release.wait()
        return {"text": "late"}

    first, channel, segmenter, _ = _guesser(slow)
    second, _, _, waiting = _guesser()
    first.consider()
    second.consider()
    segmenter.utterance = 2  # the first utterance has ended meanwhile
    release.set()
    await _settle(first)
    assert channel.sent == [] and waiting.await_count == 0
    second.consider()
    await _settle(second)
    assert waiting.await_count == 1


@pytest.mark.asyncio
async def test_closing_stops_the_one_in_flight():
    guesser, channel, _segmenter, _ = _guesser(lambda _audio: asyncio.sleep(3600))
    guesser.consider()
    await guesser.close()
    await asyncio.sleep(0)
    assert guesser._task.cancelled() and channel.sent == [] and partials._guessing is False


@pytest.mark.parametrize("interval", [0.0, 1.5])
def test_none_are_made_for_a_provider_or_when_switched_off(monkeypatch, interval):
    monkeypatch.setattr(partials, "PARTIAL_INTERVAL_SECONDS", interval)
    assert _guesser(local=True)[0].enabled is (interval > 0)
    assert _guesser(local=False)[0].enabled is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("choice", "loaded"), [("deepgram", True), (selection.LOCAL, False)])
async def test_a_partial_is_never_sent_away_and_never_loads_a_model(monkeypatch, choice, loaded):
    monkeypatch.setattr(selection, "recognition_choice", lambda: choice)
    monkeypatch.setattr(pipeline, "loaded_whisper_pipeline", lambda: MagicMock() if loaded else None)
    load, send, run = MagicMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(pipeline, "get_whisper_pipeline", load)
    monkeypatch.setattr(by_choice, "_send", send)
    monkeypatch.setattr(pipeline, "run_inference", run)
    assert await voice.recognise_clip(b"audio", "audio/wav", "", "", "u", partial=True) is None
    for untouched in (load, send, run):
        untouched.assert_not_called()


@pytest.mark.asyncio
async def test_a_partial_is_this_servers_loaded_model(monkeypatch):
    pipe, run = MagicMock(), AsyncMock(return_value={"text": "so far"})
    monkeypatch.setattr(selection, "recognition_choice", lambda: selection.LOCAL)
    monkeypatch.setattr(pipeline, "loaded_whisper_pipeline", lambda: pipe)
    monkeypatch.setattr(pipeline, "run_inference", run)
    assert await voice.recognise_clip(b"audio", "audio/wav", "lv", "", "u", partial=True) == {"text": "so far"}
    run.assert_awaited_once_with(voice._whisper_sync, pipe, b"audio", "audio/wav", "lv")
