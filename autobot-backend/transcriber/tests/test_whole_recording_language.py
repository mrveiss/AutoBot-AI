# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chosen external provider is sent when a recording is judged here first (#23663).

Invented speech, generated tones; no model runs.
"""

import asyncio
import math
import struct
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from media.audio.diarization_service import SpeakerSegment
from media.audio.pipeline import LanguageGuess
from transcriber import orchestrator as orchestrator_module
from transcriber import turn_language
from transcriber.draft import SeparationResult, store_draft
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.per_turn import draft_per_turn
from transcriber.turn_language import TurnLanguageRoute
from voice_processing.providers import (
    AUTO_LANGUAGE,
    ProviderMayHaveTaken,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
)


def _audio(path, parts, rate=16_000):
    """A WAV of ``(seconds, amplitude)`` parts."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        for seconds, amplitude in parts:
            count = int(rate * seconds)
            out.writeframes(b"".join(struct.pack("<h", int(amplitude * math.sin(i / 6))) for i in range(count)))
    return str(path)


class _Engine:
    """A provider that says which language it was told, and keeps every call."""

    def __init__(self, name, *, external=False, diarizes=False, says=None):
        self.provider_name, self.is_external, self.diarizes = name, external, diarizes
        self.told: list = []
        self._says = says

    def is_available(self):
        return True

    async def transcribe(self, audio_path, language=None):
        self.told.append(language)
        speaker = "0" if self.diarizes else None
        texts = self._says or [f"words in {language}"]
        return [TranscriptSegment(text, 0.0, 0.0, 0.9, speaker=speaker) for text in texts]


class _Ear:
    """Ranks by call order: one entry per long turn with sound."""

    def __init__(self, *rankings):
        self._rankings = list(rankings)

    def rank(self, path):
        return [LanguageGuess(code, confidence) for code, confidence in self._rankings.pop(0)]

    def score(self, path, code):
        return None


def _orchestrator(monkeypatch, ear, turns):
    """An external provider that names speakers is chosen, and this host can judge languages."""
    cloud, local = _Engine("cloud", external=True, diarizes=True), _Engine("local")
    registry = SpeechProviderRegistry()
    for code in ("lv", "ru", AUTO_LANGUAGE):
        registry.register(code, cloud, priority=10)
        registry.register(code, local, priority=1)
    registry.declare_opt_in(cloud, lambda: True)
    registry.declare_choice(lambda: "cloud")
    monkeypatch.setattr(orchestrator_module, "may_load", lambda: True)
    monkeypatch.setattr(turn_language, "WhisperEar", lambda: ear)
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = registry
    separation = SeparationResult("ran" if turns else "unavailable", turns=[SpeakerSegment(*t) for t in turns])
    monkeypatch.setattr(orchestrator, "_diarize", AsyncMock(return_value=separation))
    return orchestrator, cloud, local


@pytest.mark.asyncio
async def test_a_recording_in_two_languages_never_goes_to_the_provider_whole(tmp_path, monkeypatch):
    orchestrator, cloud, _ = _orchestrator(monkeypatch, _Ear([("lv", 0.9)], [("ru", 0.9)]), [("A", 0, 3), ("B", 3, 6)])
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    draft = await orchestrator._build_draft({"id": 1}, wav, "lv", "lv")
    assert cloud.told == ["lv", "ru"]  # one call per turn, none for the whole file
    assert [(s.label, s.text) for s in draft.segments] == [("A", "words in lv"), ("B", "words in ru")]


@pytest.mark.asyncio
async def test_a_recording_in_one_language_goes_whole_and_the_provider_is_told_it(tmp_path, monkeypatch):
    orchestrator, cloud, _ = _orchestrator(monkeypatch, _Ear([("ru", 0.9)], [("ru", 0.9)]), [("A", 0, 3), ("B", 3, 6)])
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    draft = await orchestrator._build_draft({"id": 1}, wav, AUTO_LANGUAGE, None)
    assert cloud.told == ["ru"]
    assert (draft.separation.status, draft.language) == ("provider", "ru")


@pytest.mark.asyncio
async def test_an_undecided_turn_keeps_the_whole_recording_from_the_provider(tmp_path, monkeypatch):
    orchestrator, cloud, local = _orchestrator(
        monkeypatch, _Ear([("lv", 0.9)], [("lv", 0.2)]), [("A", 0, 3), ("B", 3, 6)]
    )
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    draft = await orchestrator._build_draft({"id": 1}, wav, "lv", "lv")
    assert cloud.told == ["lv"] and local.told == []
    assert draft.unrecognised == [[3, 6, "language_undecided"]]


@pytest.mark.asyncio
async def test_without_speaker_turns_stretches_cut_at_pauses_are_judged(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS", "5")
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "5")
    orchestrator, cloud, _ = _orchestrator(monkeypatch, _Ear([("lv", 0.9)], [("ru", 0.9)]), [])
    wav = await asyncio.to_thread(_audio, tmp_path / "a.wav", [(4.5, 9000), (0.5, 0), (4.5, 9000)])
    draft = await orchestrator._build_draft({"id": 1}, wav, "lv", "lv")
    assert cloud.told == ["lv", "ru"]
    assert [s.start_time for s in draft.segments] == [0.0, 4.5]


@pytest.mark.asyncio
async def test_a_language_the_person_named_goes_whole_without_being_judged(tmp_path, monkeypatch):
    orchestrator, cloud, _ = _orchestrator(monkeypatch, _Ear(), [("A", 0, 3)])  # a ranking would raise
    wav = _audio(tmp_path / "a.wav", [(3, 9000)])
    await orchestrator._build_draft({"id": 1, "requested_language": "lv"}, wav, "lv", "lv")
    assert cloud.told == ["lv"]


@pytest.mark.asyncio
async def test_a_silent_turn_neither_decides_a_language_nor_puts_one_in_doubt(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS", "0")
    route = TurnLanguageRoute(_audio(tmp_path / "a.wav", [(3, 9000), (3, 0)]), AUTO_LANGUAGE, None, _Ear([("lv", 0.9)]))
    assert await route.only_language([SpeakerSegment("A", 0, 3), SpeakerSegment("B", 3, 6)]) == "lv"


@pytest.mark.asyncio
async def test_each_speaker_is_stored_with_the_language_of_their_own_turns(tmp_path):
    registry = SpeechProviderRegistry()
    registry.register(AUTO_LANGUAGE, _Engine("local"))
    registry.register("lv", _Engine("local-lv"))
    registry.register("ru", _Engine("local-ru"))
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    route = TurnLanguageRoute(wav, "lv", "lv", _Ear([("lv", 0.9)], [("ru", 0.9)]))
    separation = SeparationResult("ran", turns=[SpeakerSegment("A", 0, 3), SpeakerSegment("B", 3, 6)])
    draft = await draft_per_turn(registry, wav, separation, route)
    stored: dict = {}

    async def create_speaker(_recording_id, *, label, display_name, language, version):
        stored[label] = language
        return len(stored)

    db = SimpleNamespace(
        next_version=AsyncMock(return_value=1), create_speaker=create_speaker, create_segment=AsyncMock()
    )
    await store_draft(db, 1, draft, "lv")
    assert stored == {"A": "lv", "B": "ru"}


@pytest.mark.asyncio
async def test_what_is_dropped_as_noise_is_counted_and_its_text_is_not_logged(tmp_path, caplog):
    registry = SpeechProviderRegistry()
    registry.register("en", _Engine("local", says=["yes", "Subtitles by the Amara.org community"]))
    wav = _audio(tmp_path / "a.wav", [(3, 9000)])
    caplog.set_level("INFO")
    route = TurnLanguageRoute(wav, "en", "en", _Ear([("en", 0.9)]))
    separation = SeparationResult("ran", turns=[SpeakerSegment("A", 0, 3)])
    draft = await draft_per_turn(registry, wav, separation, route)
    assert [s.text for s in draft.segments] == ["yes"]
    assert draft.noise_turns == 1
    assert "known noise artifacts" in caplog.text
    assert "Amara" not in caplog.text


@pytest.mark.asyncio
async def test_a_whole_file_that_timed_out_is_not_sent_again_turn_by_turn(tmp_path, monkeypatch):
    orchestrator, cloud, _ = _orchestrator(monkeypatch, _Ear(), [("A", 0, 3)])
    wav = await asyncio.to_thread(_audio, tmp_path / "a.wav", [(3, 9000)])
    monkeypatch.setattr(cloud, "transcribe", AsyncMock(side_effect=ProviderMayHaveTaken("timed out")))
    with pytest.raises(TranscriptionUnavailableError):
        await orchestrator._build_draft({"id": 1, "requested_language": "lv"}, wav, "lv", "lv")
    assert cloud.transcribe.await_count == 1
    orchestrator._diarize.assert_not_awaited()  # the run ends there
