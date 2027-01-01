# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for Language Detection Service

The audio decides the language and the filename only breaks a tie (#22302); MVA-2185, #13162.

Every filename these tests hand to the detector is fixed, inside pytest's ``tmp_path`` (#16341).
``tempfile.NamedTemporaryFile`` draws its random part from ``a-z0-9_``, and ``_filename_tokens`` splits on
exactly those separators. A random name can therefore isolate a token that reads as a language hint nobody
asked for: CI once got ``tmpq_lv_3k.wav`` and correctly found ``lv`` in it.
"""

import types
import wave
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from media.audio import pipeline
from media.audio.identification_clip import leading_clip
from media.audio.pipeline import NOTHING_HEARD, LanguageGuess, best_language, identify_language_path
from voice_processing.language_detection import (
    SOURCE_AUDIO,
    SOURCE_DEFAULT,
    SOURCE_FILENAME,
    LanguageDetectionService,
    decide_language,
    filename_language,
    get_language_detection_service,
)
from voice_processing.providers import AUTO_LANGUAGE

_RATE = 16000


def _wav(path, seconds: float, level: int = 0) -> str:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(_RATE)
        out.writeframes(np.full(int(_RATE * seconds), level, dtype=np.int16).tobytes())
    return str(path)


@pytest.fixture(autouse=True)
def detector():
    """The speech detector, stubbed: it finds speech unless a test says otherwise. No test loads the model."""
    with patch("voice_processing.speech_detection.finds_no_speech", return_value=False) as stub:
        yield stub


def _heard(code: str, confidence: float):
    return patch("voice_processing.language_detection._hear_blocking", return_value=LanguageGuess(code, confidence))


def _late_sound(path) -> str:
    """45 s of silence, then 2 s of sound."""
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, _RATE, 0, "NONE", "not compressed"))
        out.writeframes(np.concatenate([np.zeros(45 * _RATE, np.int16), np.full(2 * _RATE, 3000, np.int16)]).tobytes())
    return str(path)


def _identify(path: str):
    """``(guess, what the feature extractor got, torch, model)`` of identification with a stubbed model."""
    seen = {}

    def features(clip, sampling_rate, return_tensors):
        seen["samples"], seen["rate"] = len(clip), sampling_rate
        return types.SimpleNamespace(input_features=MagicMock())

    logits = MagicMock()
    logits.__getitem__.return_value.float.return_value.cpu.return_value.numpy.return_value = np.array([0.0, 0.0, 9.0])
    model = MagicMock(return_value=types.SimpleNamespace(logits=logits))
    model.generation_config.lang_to_id = {"<|en|>": 1, "<|lv|>": 2}
    model.config.decoder_start_token_id = 50258
    torch = types.SimpleNamespace(tensor=MagicMock(), no_grad=MagicMock())
    with patch.object(pipeline, "lazy_torch", return_value=torch):
        guess = identify_language_path(types.SimpleNamespace(model=model, feature_extractor=features), path)
    return guess, seen, torch, model


class TestDecision:
    """The audio decides; the filename breaks a tie; nothing decided means the model's own detection."""

    def test_a_confident_guess_beats_a_contradicting_filename(self):
        decided = decide_language(LanguageGuess("lv", 0.9), "en")
        assert (decided.code, decided.source, decided.uncertain) == ("lv", SOURCE_AUDIO, False)

    def test_below_the_threshold_the_filename_decides(self):
        decided = decide_language(LanguageGuess("en", 0.3), "lv")
        assert (decided.code, decided.source, decided.guess, decided.confidence) == ("lv", SOURCE_FILENAME, "en", 0.3)
        assert decided.uncertain

    def test_uncertain_audio_with_no_filename_token_is_left_to_the_model(self):
        decided = decide_language(LanguageGuess("lv", 0.3), None)
        assert decided.uncertain and decided.code == AUTO_LANGUAGE and decided.guess == "lv"

    def test_the_threshold_is_the_env_backed_constant(self, monkeypatch):
        monkeypatch.setenv("AUTOBOT_TRANSCRIBER_LANGUAGE_ID_MIN_CONFIDENCE", "0.95")
        assert decide_language(LanguageGuess("lv", 0.9), None).uncertain

    def test_audio_not_heard_uses_the_filename_then_the_configured_default(self, monkeypatch):
        assert decide_language(None, "lv").source == SOURCE_FILENAME
        monkeypatch.setenv("AUTOBOT_TRANSCRIBER_DEFAULT_LANGUAGE", "de")
        decided = decide_language(None, None)
        assert (decided.code, decided.source, decided.confidence) == ("de", SOURCE_DEFAULT, None)


class TestService:
    @pytest.mark.asyncio
    async def test_a_latvian_clip_with_a_neutral_filename_is_detected_as_latvian(self, tmp_path):
        path = _wav(tmp_path / "meeting.wav", 1.0)
        with _heard("lv", 0.88):
            decided = await LanguageDetectionService().detect(path, "meeting.mp3")
        assert (decided.code, decided.source) == ("lv", SOURCE_AUDIO)

    @pytest.mark.asyncio
    async def test_a_model_that_cannot_run_is_treated_as_not_heard(self, tmp_path):
        path = _wav(tmp_path / "recording.wav", 1.0)
        with patch("voice_processing.language_detection._hear_blocking", side_effect=RuntimeError("cuda")):
            decided = await LanguageDetectionService().detect(path, "recording_lv.wav")
        assert (decided.code, decided.source) == ("lv", SOURCE_FILENAME)

    @pytest.mark.asyncio
    async def test_a_tampered_model_is_never_degraded_into_not_heard(self, tmp_path):
        from autobot_shared.pinned_model_registry import ModelIntegrityError

        path = _wav(tmp_path / "recording.wav", 1.0)
        with patch("voice_processing.language_detection._hear_blocking", side_effect=ModelIntegrityError("x")):
            with pytest.raises(ModelIntegrityError):
                await LanguageDetectionService().detect(path)

    @pytest.mark.asyncio
    async def test_missing_file(self):
        assert await LanguageDetectionService().detect("/nonexistent/file.wav") is None

    def test_singleton(self):
        assert get_language_detection_service() is get_language_detection_service()


class TestWhisperLanguageId:
    """Whisper's first decoder step, softmaxed over its language tokens, over the leading 30 s only."""

    def test_best_language_is_the_softmax_argmax_over_language_tokens_only(self):
        lang_to_id = {"<|en|>": 1, "<|lv|>": 2, "<|de|>": 3}
        logits = np.array([50.0, 1.0, 3.0, 1.0])  # index 0 is a non-language token and must be ignored
        guess = best_language(logits, lang_to_id)
        expected = np.exp(3.0) / (np.exp(1.0) + np.exp(3.0) + np.exp(1.0))
        assert guess.code == "lv" and guess.confidence == pytest.approx(expected)

    def test_identification_reads_only_the_leading_window_and_runs_one_decoder_step(self, tmp_path):
        guess, seen, torch, model = _identify(_wav(tmp_path / "long.wav", 40.0, level=3000))
        assert seen == {"samples": 30 * _RATE, "rate": _RATE}
        assert guess.code == "lv" and guess.confidence > 0.99
        torch.tensor.assert_called_once_with([[50258]], device=model.device)

    def test_identification_starts_at_the_first_sound_after_a_long_silence(self, tmp_path):
        guess, seen, _torch, _model = _identify(_late_sound(tmp_path / "late.wav"))
        assert seen == {"samples": 2 * _RATE, "rate": _RATE}
        assert guess.code == "lv"

    @pytest.mark.parametrize(("hint", "code"), [(None, AUTO_LANGUAGE), ("lv", "lv")])
    def test_a_silent_clip_gets_no_language_from_the_audio(self, tmp_path, hint, code):
        model = MagicMock()
        model.generation_config.lang_to_id = {"<|en|>": 1}
        guess = identify_language_path(types.SimpleNamespace(model=model), _wav(tmp_path / "quiet.wav", 1.0))
        decided = decide_language(guess, hint)
        assert guess == NOTHING_HEARD and not model.called
        assert (decided.code, decided.guess, decided.confidence) == (code, None, None)

    @pytest.mark.parametrize(("hint", "code"), [(None, AUTO_LANGUAGE), ("lv", "lv")])
    def test_loud_audio_without_speech_gets_no_language_from_the_audio(self, tmp_path, detector, hint, code):
        detector.return_value = True
        model = MagicMock()
        model.generation_config.lang_to_id = {"<|nn|>": 1}
        guess = identify_language_path(
            types.SimpleNamespace(model=model), _wav(tmp_path / "noise.wav", 1.0, level=3000)
        )
        decided = decide_language(guess, hint)
        assert guess == NOTHING_HEARD and not model.called
        assert (decided.code, decided.uncertain) == (code, True)

    def test_a_ranking_says_that_there_was_no_speech(self, tmp_path, detector):
        detector.return_value = True
        model = MagicMock()
        model.generation_config.lang_to_id = {"<|nn|>": 1}
        path = _wav(tmp_path / "noise.wav", 1.0, level=3000)
        assert pipeline.language_ranking_path(types.SimpleNamespace(model=model), path) == [NOTHING_HEARD]
        assert not model.called

    def test_a_long_silent_start_is_not_what_gets_judged(self, tmp_path):
        path = _late_sound(tmp_path / "late.wav")
        clip = leading_clip(path, 30.0, skip_silence=True)
        assert len(clip) == 2 * _RATE and clip[0] > 0.05
        assert not leading_clip(path, 30.0).any()

    def test_an_english_only_model_or_unreadable_audio_gives_no_guess(self, tmp_path):
        english_only = types.SimpleNamespace(model=types.SimpleNamespace(generation_config=None))
        assert identify_language_path(english_only, _wav(tmp_path / "a.wav", 1.0)) is None
        (tmp_path / "b.mp3").write_bytes(b"ID3 not a wav")
        model = types.SimpleNamespace(generation_config=types.SimpleNamespace(lang_to_id={"<|en|>": 1}))
        assert identify_language_path(types.SimpleNamespace(model=model), str(tmp_path / "b.mp3")) is None


class TestFilenamePatterns:
    """#13162: every listed spelling resolves; a bare code inside another word does not."""

    @pytest.mark.parametrize(
        "name", ["recording_lv_20260601.wav", "latvian_interview.wav", "meeting_lat_final.wav", "audio_LV.wav"]
    )
    def test_latvian_patterns(self, name):
        assert filename_language(name) == "lv"

    @pytest.mark.parametrize("name", ["recording_en_20260601.wav", "english_interview.wav", "meeting_EN.wav"])
    def test_english_patterns(self, name):
        assert filename_language(name) == "en"

    @pytest.mark.parametrize("name", ["recording.wav", "envelope.wav", "meeting.mp3"])
    def test_no_hint(self, name):
        assert filename_language(name) is None


class TestRouting:
    """The orchestrator routes on the decision; a language no provider covers, and AUTO, go to Whisper unhinted."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("decided_code", "guess", "routed", "recorded"),
        [("lv", "lv", "lv", "lv"), (AUTO_LANGUAGE, "lv", AUTO_LANGUAGE, None), ("it", "it", AUTO_LANGUAGE, "it")],
    )
    async def test_route_language(self, decided_code, guess, routed, recorded):
        from transcriber.orchestrator import TranscriberOrchestrator
        from voice_processing.language_detection import DetectedLanguage

        orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
        orchestrator.provider_registry = MagicMock()
        orchestrator.provider_registry.get_all_providers.side_effect = lambda code: [] if code == "it" else ["p"]
        decided = DetectedLanguage(decided_code, SOURCE_AUDIO, guess, 0.4)
        with patch("transcriber.orchestrator.detect_audio_language", AsyncMock(return_value=decided)):
            assert await orchestrator._route_language(1, "/tmp/x.wav", "meeting.mp3") == (routed, recorded)

    @pytest.mark.asyncio
    async def test_whisper_takes_auto_as_no_hint(self):
        from voice_processing.providers.whisper_provider import WhisperProvider

        provider = WhisperProvider()
        with patch.object(WhisperProvider, "_transcribe_blocking", return_value=[]) as blocking:
            await provider.transcribe("/tmp/x.wav", AUTO_LANGUAGE)
        blocking.assert_called_once_with("/tmp/x.wav", "")

    def test_a_latvian_routing_selects_a_latvian_provider_and_auto_only_local_whisper(self, monkeypatch):
        """AC2 against the registry exactly as ``initialize_providers`` builds it, with no cloud key.

        Built fresh, never from the import-time singleton: another test may have imported ``registry_init``
        first while a monkeypatched registry was in place, leaving the singleton empty.
        """
        import voice_processing.providers as providers_pkg
        import voice_processing.providers.registry_init as registry_init
        from voice_processing.providers import SpeechProviderRegistry, selection
        from voice_processing.providers.lv.late_provider import LateProvider
        from voice_processing.providers.sphinx_provider import SphinxProvider
        from voice_processing.providers.vosk_provider import VoskProvider
        from voice_processing.providers.whisper_provider import WhisperProvider

        fresh = SpeechProviderRegistry()
        monkeypatch.setattr(providers_pkg, "_registry", fresh)
        monkeypatch.setattr(selection, "_PROVIDER_MAP", {})
        for reserve in (VoskProvider, SphinxProvider):  # whatever this host has installed (#23689)
            monkeypatch.setattr(reserve, "is_available", lambda _self: False)
        registry_init.initialize_providers()
        kinds = [type(provider) for provider in fresh.get_all_providers("lv")]
        # Tilde and Generic are external and nobody chose them (#18233); Whisper is the local fallback.
        assert kinds == [LateProvider, WhisperProvider]
        assert [type(provider) for provider in fresh.get_all_providers(AUTO_LANGUAGE)] == [WhisperProvider]

    def test_initializing_twice_registers_each_provider_once(self, monkeypatch):
        """Startup imports registry_init (which initializes) and then calls it again (#22302)."""
        import voice_processing.providers as providers_pkg
        import voice_processing.providers.registry_init as registry_init
        from voice_processing.providers import SpeechProviderRegistry, selection

        fresh = SpeechProviderRegistry()
        monkeypatch.setattr(providers_pkg, "_registry", fresh)
        monkeypatch.setattr(selection, "_PROVIDER_MAP", {})
        registry_init.initialize_providers()
        once = {lang: len(fresh.get_all_providers(lang)) for lang in ("en", "lv", AUTO_LANGUAGE)}
        registry_init.initialize_providers()
        assert {lang: len(fresh.get_all_providers(lang)) for lang in once} == once
