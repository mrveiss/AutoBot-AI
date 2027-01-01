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
from transcriber.orchestrator import TranscriberOrchestrator, _failure_reason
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
    if external is not None:  # the provider was chosen (#24187)
        registry.declare_choice(lambda: external.provider_name)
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
async def test_a_turn_of_undecided_language_is_recognised_here_when_this_server_is_chosen(tmp_path):
    registry, local = _registry("lv", "de")
    wav = _audio(tmp_path / "a.wav", [(4, 9000)])
    ear = _Ear([("de", 0.3), ("lv", 0.2)], scores={"de": -1.4, "lv": -0.2})
    draft = await _draft(registry, wav, [("A", 0, 3), ("B", 3, 4)], ear)
    assert [s.text for s in draft.segments] == ["words in lv", f"words in {AUTO_LANGUAGE}"]
    assert local.transcribe.await_count == 2


@pytest.mark.asyncio
async def test_with_a_provider_chosen_an_undecided_turn_is_not_recognised_by_anything(tmp_path):
    external = _provider("cloud", external=True)
    registry, local = _registry("lv", "de", external=external)
    wav = _audio(tmp_path / "a.wav", [(4, 9000)])
    ear = _Ear([("de", 0.3), ("lv", 0.2)], scores={"de": -1.4, "lv": -0.2})
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await _draft(registry, wav, [("A", 0, 3), ("B", 3, 4)], ear)
    assert caught.value.code == "language_undecided"
    external.transcribe.assert_not_called()
    local.transcribe.assert_not_called()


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
async def test_a_turn_the_chosen_provider_fails_is_marked_and_no_engine_here_takes_it(tmp_path):
    external = _provider("cloud", external=True)
    external.transcribe = AsyncMock(side_effect=[[TranscriptSegment("said", 0.0, 0.0, 0.9)], RuntimeError("down")])
    registry, local = _registry("lv", external=external)
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    draft = await _draft(registry, wav, [("A", 0, 3), ("B", 3, 6)], _Ear([("lv", 0.9)], [("lv", 0.9)]))
    assert [s.text for s in draft.segments] == ["said"]
    assert draft.failed_turns == 1 and draft.unrecognised == [[3, 6, "provider_failed"]]
    local.transcribe.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("chosen", "code"), [("cloud", "language_not_supported"), (None, "not_configured")])
async def test_a_language_the_choice_cannot_take_is_never_taken_by_another_engine(tmp_path, chosen, code):
    external = _provider("cloud", external=True)
    registry, local = _registry("en", external=external)
    registry.declare_choice(lambda: chosen)
    wav = _audio(tmp_path / "a.wav", [(3, 9000)])
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await _draft(registry, wav, [("A", 0, 3)], _Ear([("lv", 0.9)]))
    assert caught.value.code == code
    external.transcribe.assert_not_called()
    local.transcribe.assert_not_called()


@pytest.mark.asyncio
async def test_a_speaker_only_heard_in_doubt_keeps_their_own_language(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS", "0")  # keep the short turn apart
    registry, _ = _registry("lv", "en")
    wav = _audio(tmp_path / "a.wav", [(4, 9000)])
    ear = _Ear([("lv", 0.3)], scores={"lv": -0.2})
    draft = await _draft(registry, wav, [("A", 0, 3), ("A", 3.2, 4)], ear, language="en")
    assert draft.speaker_languages == {"A": "lv"}
    assert [s.text for s in draft.segments] == ["words in lv", "words in lv"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ranking", [[], [("ru", 0.9)]])  # nothing heard; only a language that is not configured
async def test_a_long_turn_nobody_could_judge_is_never_sent_though_the_recording_has_a_language(
    tmp_path, monkeypatch, ranking
):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_LANGUAGES", "en,lv")
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS", "0")  # keep the short turn apart
    external = _provider("cloud", external=True)
    registry, local = _registry("en", external=external)
    wav = _audio(tmp_path / "a.wav", [(8, 9000)])
    ear = _Ear(ranking, [("en", 0.9)])
    draft = await _draft(registry, wav, [("A", 0, 3), ("A", 3.2, 4), ("B", 4, 7)], ear, language="en")
    assert len(draft.segments) == 1 and draft.failed_turns == 2  # A's long turn, and its short one
    local.transcribe.assert_not_called()
    assert external.transcribe.await_count == 1  # contrast: the turn of B was heard, and it is sent


@pytest.mark.asyncio
async def test_an_unjudged_turn_of_a_speaker_with_a_known_language_is_not_sent_either(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS", "0")
    external = _provider("cloud", external=True)
    registry, local = _registry("lv", external=external)
    wav = _audio(tmp_path / "a.wav", [(7, 9000)])
    await _draft(registry, wav, [("A", 0, 3), ("A", 3.2, 7)], _Ear([("lv", 0.9)], []))
    assert (external.transcribe.await_count, local.transcribe.await_count) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("heard", [True, False])
async def test_a_default_language_nobody_heard_sends_no_turn_out(tmp_path, monkeypatch, heard):
    """The configured default is not a decision about the audio."""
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
    turns = orchestrator._turn_route({}, wav, routing, language)

    assert (routing, language) == ("en", "en" if heard else None)
    if heard:
        await draft_per_turn(registry, wav, separation, turns)
    else:
        with pytest.raises(TranscriptionUnavailableError):
            await draft_per_turn(registry, wav, separation, turns)
    assert (external.transcribe.await_count, local.transcribe.await_count) == ((1, 0) if heard else (0, 0))


@pytest.mark.asyncio
async def test_a_provider_that_drops_out_gets_no_later_turn(tmp_path):
    external = _provider("cloud", external=True)
    external.is_available.side_effect = [True, False, True]
    external.transcribe = AsyncMock(return_value=[TranscriptSegment("said", 0.0, 0.0, 0.9)])
    registry, _local = _registry("lv", external=external)
    wav = _audio(tmp_path / "a.wav", [(9, 9000)])
    ear = _Ear([("lv", 0.9)], [("lv", 0.9)], [("lv", 0.9)])

    draft = await _draft(registry, wav, [("A", 0, 3), ("B", 3, 6), ("C", 6, 9)], ear)

    external.transcribe.assert_awaited_once()
    assert draft.unrecognised == [[3, 6, "provider_unavailable"], [6, 9, "provider_unavailable"]]


@pytest.mark.asyncio
async def test_a_run_that_recognises_no_turn_keeps_why_each_one_was_not(tmp_path):
    external = _provider("cloud", external=True)
    external.transcribe = AsyncMock(side_effect=RuntimeError("down"))
    registry, _local = _registry("lv", external=external)
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])

    with pytest.raises(TranscriptionUnavailableError) as caught:
        await _draft(registry, wav, [("A", 0, 3), ("B", 3, 6)], _Ear([("lv", 0.9)], [("lv", 0.9)]))

    reason = _failure_reason(caught.value)
    assert "0.00-3.00s provider_failed; 3.00-6.00s provider_failed" in reason
    assert reason.endswith("[provider_failed]")


_NO_SPEECH = [("", 0.0)]  # what a ranking says of sound without speech


@pytest.mark.asyncio
async def test_this_server_still_transcribes_turns_in_which_no_speech_was_detected(tmp_path):
    registry, local = _registry("en")
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    draft = await _draft(registry, wav, [("A", 0, 3), ("B", 3, 6)], _Ear(_NO_SPEECH, _NO_SPEECH))
    assert (local.transcribe.await_count, draft.noise_turns, draft.failed_turns) == (2, 0, 0)
    assert len(draft.segments) == 2


@pytest.mark.asyncio
async def test_with_a_provider_chosen_speechless_turns_are_listed_not_sent_and_the_run_completes(tmp_path):
    external = _provider("cloud", external=True)
    registry, local = _registry("en", external=external)
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    draft = await _draft(registry, wav, [("A", 0, 3), ("B", 3, 6)], _Ear(_NO_SPEECH, _NO_SPEECH))
    assert draft.segments == []
    assert draft.unrecognised == [[0, 3, "no_speech_detected"], [3, 6, "no_speech_detected"]]
    assert (external.transcribe.await_count, local.transcribe.await_count) == (0, 0)


@pytest.mark.asyncio
async def test_a_failed_turn_beside_a_speechless_one_still_fails_the_run(tmp_path):
    external = _provider("cloud", external=True)
    external.transcribe = AsyncMock(side_effect=RuntimeError("down"))
    registry, _local = _registry("lv", external=external)
    wav = _audio(tmp_path / "a.wav", [(6, 9000)])
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await _draft(registry, wav, [("A", 0, 3), ("B", 3, 6)], _Ear([("lv", 0.9)], _NO_SPEECH))
    assert caught.value.code == "provider_failed"


@pytest.mark.asyncio
async def test_a_speechless_stretch_does_not_split_the_language_or_withhold_short_turns(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS", "0")
    external = _provider("cloud", external=True)
    registry, local = _registry("lv", external=external)
    wav = _audio(tmp_path / "a.wav", [(7, 9000)])
    turns = [SpeakerSegment("A", 0, 3), SpeakerSegment("B", 3, 6), SpeakerSegment("B", 6.2, 7)]
    route = TurnLanguageRoute(wav, "lv", "lv", _Ear([("lv", 0.9)], _NO_SPEECH))

    assert await route.only_language(turns) == "lv"
    draft = await draft_per_turn(registry, wav, SeparationResult("ran", turns=turns), route)

    assert draft.unrecognised == [[3, 6, "no_speech_detected"]]  # shown, not dropped
    assert (external.transcribe.await_count, local.transcribe.await_count, draft.noise_turns) == (2, 0, 0)


@pytest.mark.asyncio
async def test_a_long_turn_without_speech_is_listed_as_one_stretch(tmp_path):
    """It is judged in stretches, and none of them was sent or dropped."""
    external = _provider("cloud", external=True)
    registry, _local = _registry("en", external=external)
    wav = _audio(tmp_path / "a.wav", [(75, 9000)])
    draft = await _draft(registry, wav, [("A", 0, 75)], _Ear(*[_NO_SPEECH] * 5))
    assert draft.unrecognised == [[0, 75, "no_speech_detected"]]
    assert external.transcribe.await_count == 0
