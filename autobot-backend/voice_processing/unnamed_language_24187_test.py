# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: audio of no named language still reaches the chosen provider, and long audio reaches it in pieces."""

import wave
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from media.audio import model_gate
from transcriber import orchestrator as orchestrator_module
from transcriber.orchestrator import TranscriberOrchestrator
from voice_processing import language_detection, long_audio
from voice_processing import providers as speech
from voice_processing.providers import registry_init, selection, unnamed_language
from voice_processing.providers.cloud.google_provider import GoogleSpeechProvider
from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.providers.lv.tilde_provider import TildeProvider

_SAID = [speech.TranscriptSegment("said", 0.0, 1.0, 0.9)]


class _Provider(speech.SpeechProvider):
    def __init__(self, name, *, external=True, detects=False, languages=("en", "lv")):
        self._name, self.is_external, self.detects_language = name, external, detects
        self._languages = list(languages)
        self.transcribe = AsyncMock(return_value=_SAID)

    provider_name = property(lambda self: self._name)
    supported_languages = property(lambda self: self._languages)

    def is_available(self) -> bool:
        return True

    async def transcribe(self, audio_path, language=None):  # replaced per instance
        raise NotImplementedError


def _registry(choice, *, detects=False, languages=("en", "lv")):
    cloud = _Provider("cloud", detects=detects, languages=languages)
    local = _Provider("local", external=False)
    registry = speech.SpeechProviderRegistry()
    for code in [*cloud.supported_languages, *([speech.AUTO_LANGUAGE] if detects else [])]:
        registry.register(code, cloud, priority=20)
    for code in ("en", "lv", speech.AUTO_LANGUAGE):
        registry.register(code, local, priority=5)
    registry.declare_opt_in(cloud, lambda: choice == "cloud")
    registry.declare_choice(lambda: choice)
    return registry, cloud, local


def _configure(monkeypatch, stt=None, interface=None):
    """The two language settings as the config layer would give them."""
    sections = {"voice_interface": {"stt_language": stt} if stt else {}, "ui": {"language": interface}}
    monkeypatch.setattr("config.get_config_section", lambda section: sections.get(section, {}))


async def _sent_as(registry, engine) -> str:
    await registry.transcribe_with_fallback("a.wav", speech.AUTO_LANGUAGE)
    return engine.transcribe.await_args.args[1]


@pytest.mark.asyncio
async def test_a_provider_that_detects_is_given_no_language(monkeypatch):
    registry, cloud, _local = _registry("cloud", detects=True)
    _configure(monkeypatch, stt="lv")

    assert await _sent_as(registry, cloud) == speech.AUTO_LANGUAGE


@pytest.mark.asyncio
async def test_another_provider_gets_the_language_set_for_speech(monkeypatch):
    registry, cloud, _local = _registry("cloud")
    _configure(monkeypatch, stt="lv-LV", interface="en")

    assert await _sent_as(registry, cloud) == "lv"


@pytest.mark.asyncio
async def test_with_this_server_chosen_nothing_changes(monkeypatch):
    registry, cloud, local = _registry("local")
    _configure(monkeypatch, stt="lv")

    assert await _sent_as(registry, local) == speech.AUTO_LANGUAGE
    cloud.transcribe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["en", "lv"])
async def test_without_it_the_interface_language_is_not_sent_and_the_refusal_names_it(monkeypatch, interface):
    registry, cloud, _local = _registry("cloud")
    _configure(monkeypatch, interface=interface)

    with pytest.raises(speech.TranscriptionUnavailableError) as refused:
        await registry.transcribe_with_fallback("a.wav", speech.AUTO_LANGUAGE)

    assert refused.value.code == speech.LANGUAGE_NOT_SET
    assert unnamed_language.SPEECH_LANGUAGE_SETTING in str(refused.value)
    cloud.transcribe.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_undecided_turn_still_reaches_no_provider_that_detects():
    """Owner decision on #23663: per turn, undecided speech is never sent out."""
    registry, cloud, _local = _registry("cloud", detects=True)

    with pytest.raises(speech.TranscriptionUnavailableError):
        await registry.transcribe_local("a.wav", speech.AUTO_LANGUAGE)

    cloud.transcribe.assert_not_awaited()


def test_only_the_providers_that_detect_are_registered_for_unnamed_audio():
    registry = speech.SpeechProviderRegistry()
    registry_init._register_cloud(registry)

    registered = {provider.provider_name for provider, _priority in registry._providers[speech.AUTO_LANGUAGE]}

    assert registered == {"Deepgram", "AssemblyAI", "OpenAI-compatible speech server"}  # #23314


def _wav(path, seconds, loud=True):
    samples = np.full(int(seconds * 16_000), 8_000 if loud else 0, dtype="<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16_000)
        out.writeframes(samples.tobytes())
    return str(path)


def test_audio_within_the_limit_goes_whole(tmp_path):
    assert long_audio.spans_to_send(_wav(tmp_path / "a.wav", 5), 60) is None


@pytest.mark.parametrize("limit", [60, 10])
def test_longer_audio_is_cut_into_pieces_within_the_limit_covering_it(tmp_path, limit):
    spans = long_audio.spans_to_send(_wav(tmp_path / "a.wav", 150), limit)

    assert all(end - start <= limit for start, end in spans)
    assert spans[0][0] == 0 and spans[-1][1] == pytest.approx(150, abs=0.1)
    assert all(before[1] == pytest.approx(after[0]) for before, after in zip(spans, spans[1:]))


def test_silent_pieces_are_not_sent(tmp_path):
    assert long_audio.spans_to_send(_wav(tmp_path / "a.wav", 150, loud=False), 60) == []


class _Minute:
    """A provider that takes a minute a call and names a word per segment, speakers afresh each call."""

    max_audio_seconds = 60

    def __init__(self):
        self.lengths = []

    async def transcribe(self, audio_path, language=None):
        with wave.open(audio_path, "rb") as sent:
            self.lengths.append(sent.getnframes() / sent.getframerate())
        return [
            speech.TranscriptSegment(word, at, at + 1, 1.0, speaker="SPEAKER_01", words=[_word(word, at)])
            for at, word in ((0.0, "one"), (2.0, "two"))
        ]


def _word(word, at):
    return {"word": word, "start": at, "end": at + 1}


@pytest.mark.asyncio
async def test_a_long_file_is_sent_in_pieces_and_placed_at_its_own_times(tmp_path):
    provider = _Minute()

    segments = await long_audio.transcribe_within_limit(provider, _wav(tmp_path / "a.wav", 150), "en")

    assert len(provider.lengths) > 2 and all(length <= 60 for length in provider.lengths)
    assert [s.text for s in segments] == ["one two"] * len(provider.lengths)
    assert {s.speaker for s in segments} == {None}
    starts = [s.start_time for s in segments]
    assert starts[0] == 0 and starts == sorted(starts) and starts[1] > 0
    assert segments[1].words[1]["start"] == pytest.approx(starts[1] + 2)


class _Sentences:
    """A provider that names speakers or gives no word times, so its own times are all there is."""

    max_audio_seconds = 60

    def __init__(self, speaker):
        self.speaker = speaker

    async def transcribe(self, audio_path, language=None):
        return [
            speech.TranscriptSegment(word, at, at + 1, 1.0, speaker=self.speaker)
            for at, word in ((0.0, "one"), (2.0, "two"))
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("speaker", [None, "SPEAKER_01"])
async def test_a_piece_keeps_its_sentence_times_without_word_times(tmp_path, speaker):
    segments = await long_audio.transcribe_within_limit(_Sentences(speaker), _wav(tmp_path / "a.wav", 150), "en")

    assert [s.text for s in segments[:4]] == ["one", "two", "one", "two"]
    assert segments[1].start_time == pytest.approx(segments[0].start_time + 2)
    assert segments[2].start_time > segments[1].start_time


@pytest.mark.parametrize("cls", [GoogleSpeechProvider, TildeProvider, GenericProvider])
def test_the_providers_with_a_call_limit_declare_it(cls):
    assert cls.max_audio_seconds == 60


@pytest.mark.asyncio
@pytest.mark.parametrize(("external", "routed"), [(True, "xx"), (False, speech.AUTO_LANGUAGE)])
async def test_a_chosen_provider_is_told_a_language_it_lacks_so_it_refuses_it_by_name(external, routed):
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = MagicMock()
    orchestrator.provider_registry.get_all_providers.return_value = []
    orchestrator.provider_registry.external_provider_chosen.return_value = external

    assert await orchestrator._routing("xx") == routed


@pytest.mark.asyncio
@pytest.mark.parametrize(("external", "routed"), [(True, speech.AUTO_LANGUAGE), (False, "en")])
async def test_a_fallback_default_is_not_a_stated_language(monkeypatch, external, routed):
    detected = language_detection.DetectedLanguage("en", language_detection.SOURCE_DEFAULT)
    monkeypatch.setattr(orchestrator_module, "detect_audio_language", AsyncMock(return_value=detected))
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = MagicMock()
    orchestrator.provider_registry.external_provider_chosen.return_value = external
    orchestrator.provider_registry.get_all_providers.return_value = [] if external else [object()]

    assert await orchestrator._route_language(1, "a.wav", "a.wav") == (routed, None)


@pytest.mark.parametrize(
    ("chosen", "here", "allowed"),
    [
        ("local", True, True),
        ("local", False, False),
        ("deepgram", True, True),
        ("deepgram", False, False),
        (None, True, False),
    ],
)
def test_the_default_model_is_loaded_only_when_it_is_already_here(monkeypatch, chosen, here, allowed):
    monkeypatch.setattr(selection, "recognition_choice", lambda: chosen)
    monkeypatch.setattr(model_gate, "default_model_here", lambda: here)

    assert model_gate.may_load() is allowed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("external", "here", "requested", "judged"),
    [(True, False, None, False), (True, True, None, True), (True, False, "lv", True), (False, False, None, True)],
)
async def test_turns_are_sent_one_by_one_only_when_their_language_can_be_known(
    monkeypatch, external, here, requested, judged
):
    monkeypatch.setattr(orchestrator_module, "may_load", lambda: here)
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = MagicMock()
    orchestrator.provider_registry.external_provider_chosen.return_value = external

    assert await orchestrator._turns_can_be_judged({"requested_language": requested}) is judged
