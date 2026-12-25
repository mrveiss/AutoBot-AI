# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Language per speaker turn (#23663). Invented speech, generated tones; no model runs."""

import math
import struct
import wave
from unittest.mock import AsyncMock, create_autospec

import pytest

from media.audio.diarization_service import SpeakerSegment
from media.audio.pipeline import LanguageGuess, transcribe_path
from transcriber.draft import SeparationResult
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.per_turn import draft_per_turn
from transcriber.turn_language import TurnLanguageRoute
from voice_processing import language_detection
from voice_processing.providers import (
    AUTO_LANGUAGE,
    SpeechProvider,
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


class _Ear:
    """Ranks by call order: one entry per long turn."""

    def __init__(self, *rankings, scores=None):
        self._rankings = list(rankings)
        self._scores = scores or {}

    def rank(self, path):
        return [LanguageGuess(code, confidence) for code, confidence in self._rankings.pop(0)]

    def score(self, path, code):
        return self._scores.get(code)


def _provider(name, *, external=False, text=None):
    provider = create_autospec(SpeechProvider, instance=True, spec_set=True)
    type(provider).provider_name = name
    provider.is_available.return_value = True
    provider.is_external = external

    async def said(path, language=None):
        return [TranscriptSegment(text or f"words in {language}", 0.0, 0.0, 0.9)]

    provider.transcribe = AsyncMock(side_effect=said)
    return provider


def _registry(*codes, external=None):
    registry = SpeechProviderRegistry()
    local = _provider("local")
    registry.register(AUTO_LANGUAGE, local)
    for code in codes:
        if external is not None:
            registry.register(code, external, priority=10)
            registry.declare_opt_in(external, lambda: True)
        registry.register(code, local, priority=1)
    return registry, local


async def _draft(registry, wav, turns, ear, language=None):
    separation = SeparationResult("ran", turns=[SpeakerSegment(*t) for t in turns])
    route = TurnLanguageRoute(wav, language or AUTO_LANGUAGE, language, ear)
    return await draft_per_turn(registry, wav, separation, route)


@pytest.mark.asyncio
async def test_two_languages_each_in_their_own_and_speakers_keep_their_own(tmp_path):
    registry, _ = _registry("lv", "ru")
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    ear = _Ear([("lv", 0.9)], [("ru", 0.9)])
    draft = await _draft(registry, wav, [("A", 0, 3), ("B", 3, 6)], ear)
    assert [s.text for s in draft.segments] == ["words in lv", "words in ru"]
    assert draft.speaker_languages == {"A": "lv", "B": "ru"}


@pytest.mark.asyncio
async def test_a_short_turn_takes_its_speakers_language_and_is_never_heard(tmp_path):
    registry, _ = _registry("lv", "ko")
    wav = _audio(tmp_path / "a.wav", [(5, 9000)])
    ear = _Ear([("lv", 0.9)])  # a second ranking would raise: the short turn is not asked
    draft = await _draft(registry, wav, [("A", 0, 3), ("B", 3, 3.5), ("A", 4, 5)], ear, language="en")
    assert [s.text for s in draft.segments] == ["words in lv", "words in en", "words in lv"]


@pytest.mark.asyncio
async def test_a_turn_of_undecided_language_stays_on_this_host(tmp_path):
    external = _provider("cloud", external=True)
    registry, local = _registry("lv", "de", external=external)
    wav = _audio(tmp_path / "a.wav", [(4, 9000)])
    ear = _Ear([("de", 0.3), ("lv", 0.2)], scores={"de": -1.4, "lv": -0.2})
    draft = await _draft(registry, wav, [("A", 0, 3), ("B", 3, 4)], ear)
    external.transcribe.assert_not_called()
    assert [s.text for s in draft.segments] == ["words in lv", f"words in {AUTO_LANGUAGE}"]
    assert local.transcribe.await_count == 2


@pytest.mark.asyncio
async def test_the_languages_tried_are_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_LANGUAGES", "lv,ru")
    registry, _ = _registry("lv", "ru", "de")
    wav = _audio(tmp_path / "a.wav", [(3, 9000)])
    draft = await _draft(registry, wav, [("A", 0, 3)], _Ear([("de", 0.8), ("ru", 0.7)]))
    assert [s.text for s in draft.segments] == ["words in ru"]


@pytest.mark.asyncio
async def test_noise_is_dropped_and_counted_and_short_answers_are_kept(tmp_path, caplog):
    registry = SpeechProviderRegistry()
    registry.register("en", _provider("local", text="yes"))
    wav = _audio(tmp_path / "a.wav", [(1, 0), (1, 9000)])
    caplog.set_level("INFO", logger="transcriber.per_turn")
    draft = await _draft(registry, wav, [("A", 0, 1), ("B", 1, 2)], _Ear(), language="en")
    assert [s.text for s in draft.segments] == ["yes"]
    assert draft.noise_turns == 1
    assert "dropped as noise" in caplog.text


def test_no_decoder_prompt_is_passed_so_none_can_come_back_as_speech(tmp_path):
    calls = []

    def pipe(inputs, *, return_timestamps, generate_kwargs):
        calls.append(generate_kwargs)
        return {"text": "ok"}

    transcribe_path(pipe, _audio(tmp_path / "a.wav", [(1, 9000)]), language="lv")
    assert calls == [{"language": "lv"}]


@pytest.mark.asyncio
async def test_a_doubtful_turn_reaches_the_local_engine_of_its_language(tmp_path):
    registry, general = _registry()
    latvian = _provider("latvian-local", text="latvian engine")
    registry.register("lv", latvian, priority=10)
    wav = _audio(tmp_path / "a.wav", [(3, 9000)])
    draft = await _draft(registry, wav, [("A", 0, 3)], _Ear([("lv", 0.3)], scores={"lv": -0.2}))
    assert [s.text for s in draft.segments] == ["latvian engine"]
    general.transcribe.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("local_works", [True, False])
async def test_a_turn_only_the_failed_cloud_covers_is_taken_on_this_host(tmp_path, local_works):
    registry, local = _registry()
    cloud = _provider("cloud", external=True)
    cloud.transcribe = AsyncMock(side_effect=RuntimeError("down"))
    registry.register("lv", cloud)
    registry.declare_opt_in(cloud, lambda: True)
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    turns, ear = [("A", 0, 3), ("B", 3, 6)], _Ear([("lv", 0.9)], [("lv", 0.9)])
    if local_works:
        draft = await _draft(registry, wav, turns, ear)
        assert [s.label for s in draft.segments] == ["A", "B"] and draft.failed_turns == 0
    else:
        local.transcribe = AsyncMock(side_effect=RuntimeError("no model"))
        with pytest.raises(TranscriptionUnavailableError) as caught:
            await _draft(registry, wav, turns, ear)
        assert {"cloud: RuntimeError", "local: RuntimeError"} <= set(caught.value.reasons)
    assert cloud.transcribe.await_count == 1


@pytest.mark.asyncio
async def test_a_speaker_only_heard_in_doubt_keeps_their_own_language_on_this_host(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS", "0")  # keep the short turn apart
    external = _provider("cloud", external=True)
    registry, _ = _registry("lv", "en", external=external)
    wav = _audio(tmp_path / "a.wav", [(4, 9000)])
    ear = _Ear([("lv", 0.3)], scores={"lv": -0.2})
    draft = await _draft(registry, wav, [("A", 0, 3), ("A", 3.2, 4)], ear, language="en")
    assert draft.speaker_languages == {"A": "lv"}
    assert [s.text for s in draft.segments] == ["words in lv", "words in lv"]
    external.transcribe.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("ranking", [[], [("ru", 0.9)]])  # nothing heard; only a language that is not configured
async def test_a_long_turn_nobody_could_judge_stays_on_this_host_though_the_recording_has_a_language(
    tmp_path, monkeypatch, ranking
):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_LANGUAGES", "en,lv")
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS", "0")  # keep the short turn apart
    external = _provider("cloud", external=True)
    registry, local = _registry("en", external=external)
    wav = _audio(tmp_path / "a.wav", [(8, 9000)])
    turns = [("A", 0, 3), ("A", 3.2, 4), ("B", 4, 7)]
    draft = await _draft(registry, wav, turns, _Ear(ranking, [("en", 0.9)]), language="en")
    assert len(draft.segments) == 3 and draft.failed_turns == 0
    assert local.transcribe.await_count == 2  # the long turn of A, and the short one that has nothing else to go by
    assert external.transcribe.await_count == 1  # contrast: the turn of B was heard, and it is sent


@pytest.mark.asyncio
async def test_an_unjudged_turn_of_a_speaker_with_a_known_language_stays_on_this_host_too(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS", "0")
    external = _provider("cloud", external=True)
    registry, local = _registry("lv", external=external)
    wav = _audio(tmp_path / "a.wav", [(7, 9000)])
    await _draft(registry, wav, [("A", 0, 3), ("A", 3.2, 7)], _Ear([("lv", 0.9)], []))
    assert (external.transcribe.await_count, local.transcribe.await_count) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("heard", [True, False])
async def test_a_default_language_nobody_heard_sends_no_turn_out(tmp_path, monkeypatch, heard):
    """The configured default is where the local engine starts, not a decision about the audio."""
    external = _provider("cloud", external=True)
    registry, local = _registry("en", external=external)
    wav = _audio(tmp_path / "a.wav", [(1, 9000)])
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = registry
    source = language_detection.SOURCE_AUDIO if heard else language_detection.SOURCE_DEFAULT
    detected = language_detection.DetectedLanguage("en", source)
    monkeypatch.setattr("transcriber.orchestrator.detect_audio_language", AsyncMock(return_value=detected))

    routing, language = await orchestrator._route_language(1, wav, "a.wav")
    separation = SeparationResult("ran", turns=[SpeakerSegment("A", 0, 1)])  # one short turn: it is never heard
    draft = await draft_per_turn(registry, wav, separation, orchestrator._turn_route({}, wav, routing, language))

    assert (routing, language) == ("en", "en" if heard else None)
    assert (external.transcribe.await_count, local.transcribe.await_count) == ((1, 0) if heard else (0, 1))
    assert [s.text for s in draft.segments] == ["words in en"]  # the default still helps the local engine
