# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Long turns and recordings without turns, judged and cut in stretches (#23663, #23731).

Generated tones; no model runs.
"""

import asyncio
import math
import os
import struct
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from media.audio.diarization_service import SpeakerSegment
from media.audio.pipeline import LanguageGuess
from transcriber.draft import Draft, SeparationResult
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.per_turn import RecordingRoute, draft_per_turn, with_stretches
from transcriber.turn_language import TurnLanguageRoute
from voice_processing.providers import SpeechProviderRegistry, TranscriptionUnavailableError, TranscriptSegment

_RATE = 16_000


def _audio(path, parts) -> str:
    """A WAV of ``(seconds, amplitude)`` parts. BLOCKING."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(_RATE)
        for seconds, amplitude in parts:
            count = int(_RATE * seconds)
            out.writeframes(b"".join(struct.pack("<h", int(amplitude * math.sin(i / 6))) for i in range(count)))
    return str(path)


class _Ear:
    """Ranks by call order, and notes the length and folder of what it was given."""

    def __init__(self, *codes):
        self._codes = list(codes)
        self.seconds, self.folders = [], []

    def rank(self, path):
        with wave.open(path, "rb") as heard:
            self.seconds.append(heard.getnframes() / heard.getframerate())
        self.folders.append(os.path.dirname(path))
        return [LanguageGuess(self._codes.pop(0), 0.9)]


class _Engine:
    provider_name, is_external, diarizes = "fake", False, False

    def __init__(self):
        self.told, self.folders = [], []

    def is_available(self):
        return True

    async def transcribe(self, audio_path, language=None):
        self.told.append(language)
        self.folders.append(os.path.dirname(audio_path))
        return [TranscriptSegment(f"words in {language}", 0.0, 0.0, 0.9)]


def _registry(engine, *codes) -> SpeechProviderRegistry:
    registry = SpeechProviderRegistry()
    for code in codes:
        registry.register(code, engine)
    return registry


@pytest.fixture
def long_turn(tmp_path, monkeypatch) -> str:
    """50 s with one pause, at 27 s."""
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "5")
    return _audio(tmp_path / "turn.wav", [(27, 9000), (0.5, 0), (22.5, 9000)])


@pytest.mark.asyncio
async def test_a_long_turn_that_changes_language_is_never_one_decided_language(long_turn):
    ear = _Ear("lv", "ru")
    route = TurnLanguageRoute(long_turn, "lv", "lv", ear)
    assert await route.only_language([SpeakerSegment("A", 0, 50)]) is None
    assert len(ear.seconds) == 2 and max(ear.seconds) <= 30


@pytest.mark.asyncio
async def test_each_stretch_of_a_long_turn_is_transcribed_in_its_own_language(long_turn, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS", "600")  # the turn setting is past the window
    engine, ear = _Engine(), _Ear("lv", "ru")
    route = TurnLanguageRoute(long_turn, "lv", "lv", ear)
    separation = SeparationResult("ran", turns=[SpeakerSegment("A", 0, 50)])
    draft = await draft_per_turn(_registry(engine, "lv", "ru"), long_turn, separation, route)
    assert engine.told == ["lv", "ru"]
    assert [s.text for s in draft.segments] == ["words in lv", "words in ru"]


@pytest.mark.asyncio
async def test_a_silent_stretch_of_a_long_turn_is_not_judged(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS", "5")
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "0.5")
    wav = await asyncio.to_thread(_audio, tmp_path / "a.wav", [(4.6, 9000), (5.4, 0), (4, 9000)])
    route = TurnLanguageRoute(wav, "lv", None, _Ear("lv", "lv"))  # a third ranking would raise
    assert await route.only_language([SpeakerSegment("A", 0, 14)]) == "lv"


@pytest.mark.asyncio
async def test_slices_are_kept_beside_the_recording_and_removed(long_turn):
    engine, ear = _Engine(), _Ear("lv", "lv")
    route = TurnLanguageRoute(long_turn, "lv", "lv", ear)
    separation = SeparationResult("ran", turns=[SpeakerSegment("A", 0, 50)])
    await draft_per_turn(_registry(engine, "lv"), long_turn, separation, route)
    folder = os.path.dirname(long_turn)
    assert set(ear.folders + engine.folders) == {folder}
    assert await asyncio.to_thread(os.listdir, folder) == ["turn.wav"]


def test_a_recording_without_turns_keeps_no_sliver_at_its_end(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS", "5")
    wav = _audio(tmp_path / "a.wav", [(5.2, 9000)])
    turns = with_stretches(wav, SeparationResult("unavailable")).turns
    assert [(t.start_time, t.end_time) for t in turns] == [(0.0, 5.2)]


class _FailsAfterFirst(_Engine):
    async def transcribe(self, audio_path, language=None):
        if self.told:
            raise RuntimeError("down")
        return await super().transcribe(audio_path, language)


def _orchestrator(earlier: list) -> TranscriberOrchestrator:
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.db = SimpleNamespace(list_segments=AsyncMock(return_value=earlier))
    return orchestrator


async def _mostly_failed_draft(tmp_path) -> Draft:
    wav = await asyncio.to_thread(_audio, tmp_path / "a.wav", [(6, 9000)])
    turns = [SpeakerSegment("A", 0, 1), SpeakerSegment("B", 1, 6)]
    registry = _registry(_FailsAfterFirst(), "lv")
    return await draft_per_turn(registry, wav, SeparationResult("ran", turns=turns), RecordingRoute("lv", "lv"))


@pytest.mark.asyncio
async def test_a_run_that_recognised_little_does_not_replace_an_earlier_transcript(tmp_path):
    draft = await _mostly_failed_draft(tmp_path)
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await _orchestrator([{"id": 1}])._keep_a_better_transcript(1, "lv", draft)
    assert caught.value.unrecognised == [[1, 6, "engine_failed"]]
    assert "earlier transcript is kept" in str(caught.value)


@pytest.mark.asyncio
async def test_without_an_earlier_transcript_what_was_understood_is_kept(tmp_path):
    draft = await _mostly_failed_draft(tmp_path)
    await _orchestrator([])._keep_a_better_transcript(1, "lv", draft)
    assert [s.text for s in draft.segments] == ["words in lv"]
