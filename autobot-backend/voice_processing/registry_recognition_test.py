# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voice processing system transcribes through the provider registry (#23678)."""

import wave
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from voice_processing.models import AudioInput
from voice_processing.providers import ProviderTranscription, SpeechProviderRegistry, TranscriptSegment
from voice_processing.providers.cloud.assemblyai_provider import AssemblyAIProvider
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
from voice_processing.registry_recognition import RegistryRecognitionEngine, write_wav
from voice_processing.system import VoiceProcessingSystem
from voice_processing.types import SpeechQuality


def _input(data) -> AudioInput:
    return AudioInput("a1", data, 16000, 1.0, "raw", 1, 0.0, {})


@pytest.mark.asyncio
async def test_the_words_come_from_the_registry_for_the_requested_language():
    registry = MagicMock()
    registry.transcribe_with_fallback = AsyncMock(
        return_value=ProviderTranscription(None, [TranscriptSegment("open the browser", 0.0, 1.0, 0.9)])
    )
    engine = RegistryRecognitionEngine()
    with patch("voice_processing.providers.get_speech_provider_registry", return_value=registry):
        heard = await engine._perform_speech_recognition(_input(np.full(1600, 0.5, dtype=np.float32)), "de")
    assert (heard["transcription"], heard["confidence"]) == ("open the browser", 0.9)
    assert registry.transcribe_with_fallback.await_args.args[1] == "de"


def test_the_system_uses_the_registry_engine():
    with patch("voice_processing.system.MemoryManager"):
        assert isinstance(VoiceProcessingSystem().speech_recognition, RegistryRecognitionEngine)


def test_float_samples_are_written_as_sixteen_bit_pcm(tmp_path):
    path = str(tmp_path / "a.wav")
    write_wav(_input(np.full(100, 0.5, dtype=np.float32)), path)
    with wave.open(path, "rb") as wav:
        assert (wav.getframerate(), wav.getsampwidth(), wav.getnframes()) == (16000, 2, 100)


def test_without_the_speech_library_the_registry_text_is_still_filtered_and_reported():
    engine = RegistryRecognitionEngine()
    engine.recognizer = None
    heard = {"transcription": "Subtitles by the Amara.org community", "confidence": 0.9, "language": "en"}
    filtered = engine._discard_silence_artifacts(heard, _input(np.full(1600, 0.5, dtype=np.float32)))
    assert filtered["transcription"] == "" and filtered["silence_artifact_discarded"] is True
    result = engine._build_recognition_result(
        _input(b""), {**filtered, "alternatives": []}, [], SpeechQuality.GOOD, 0.0, 0.0
    )
    assert engine.has_recognition and result.metadata["engine"] == "speech_provider_registry"


def _status_with(registry) -> bool:
    with patch("voice_processing.system.MemoryManager"):
        system = VoiceProcessingSystem()
    with patch("voice_processing.providers.get_speech_provider_registry", return_value=registry):
        return system.get_system_status()["speech_recognition_available"]


def _local(can_run: bool):
    return MagicMock(is_external=False, **{"is_available.return_value": can_run})


@pytest.mark.parametrize("local_can_run", [True, False])
def test_the_status_reports_what_the_local_providers_say_and_never_asks_an_external_one(local_can_run):
    external = MagicMock(is_external=True)
    registry = SpeechProviderRegistry()
    registry.register("en", external, priority=20)
    registry.register("en", _local(local_can_run), priority=5)
    assert _status_with(registry) is local_can_run
    external.is_available.assert_not_called()


def test_a_local_provider_of_another_language_does_not_count():
    registry = SpeechProviderRegistry()
    registry.register("lv", _local(True))
    assert _status_with(registry) is False


@pytest.mark.parametrize("selected, expected", [("deepgram", True), ("assemblyai", False), (None, False)])
def test_only_the_selected_cloud_provider_counts_and_it_is_not_asked(monkeypatch, selected, expected):
    monkeypatch.setattr("voice_processing.providers.selection.get_active_asr_provider_id", lambda: selected)
    cloud = MagicMock(spec=DeepgramProvider, is_external=True)
    registry = SpeechProviderRegistry()
    registry.register("en", cloud)
    assert _status_with(registry) is expected
    cloud.is_available.assert_not_called()


@pytest.mark.parametrize(
    "selected, fallthrough, expected",
    [("deepgram", "false", True), ("assemblyai", "false", False), ("assemblyai", "true", True)],
)
def test_a_selected_cloud_provider_counts_only_where_the_chain_reaches_it(monkeypatch, selected, fallthrough, expected):
    """Behind another cloud provider the selected one gets no audio unless external fallthrough is on."""
    monkeypatch.setenv("AUTOBOT_SPEECH_EXTERNAL_FALLTHROUGH", fallthrough)
    monkeypatch.setattr("voice_processing.providers.selection.get_active_asr_provider_id", lambda: selected)
    registry = SpeechProviderRegistry()
    registry.register("en", MagicMock(spec=DeepgramProvider, is_external=True))
    registry.register("en", MagicMock(spec=AssemblyAIProvider, is_external=True))
    registry.register("en", _local(False))
    assert _status_with(registry) is expected
