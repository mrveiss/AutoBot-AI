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
from voice_processing.providers import ProviderTranscription, TranscriptSegment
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
