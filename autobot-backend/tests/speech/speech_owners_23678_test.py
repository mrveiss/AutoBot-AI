# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The offline engine, the Vosk provider and the microphone capture owners (#23678)."""

from unittest.mock import MagicMock, patch

import pytest

from media.audio.microphone import MicrophoneUnavailableError, capture_phrase_wav
from services.offline_speech import OfflineSpeechEngine, OfflineSpeechUnavailable
from voice_processing.providers import ProviderUnavailable
from voice_processing.providers.vosk_provider import VoskProvider
from voice_processing.tts_engine import TextToSpeechEngine


def test_the_offline_engine_applies_rate_and_volume_on_every_call():
    driver = MagicMock()
    with patch.dict("sys.modules", {"pyttsx3": MagicMock(init=MagicMock(return_value=driver))}):
        engine = OfflineSpeechEngine()
        engine.speak("hi", 120, 0.5)
    assert [call.args for call in driver.setProperty.call_args_list] == [("rate", 120), ("volume", 0.5)]
    driver.say.assert_called_once_with("hi")


def test_a_host_without_the_offline_engine_says_so():
    with patch.dict("sys.modules", {"pyttsx3": None}):
        engine = OfflineSpeechEngine()
        assert not engine.available
        with pytest.raises(OfflineSpeechUnavailable):
            engine.synthesize_wav("hi")


def test_the_voice_processing_engine_uses_the_shared_offline_engine():
    shared = MagicMock()
    with patch("voice_processing.tts_engine.get_offline_speech_engine", return_value=shared):
        assert TextToSpeechEngine().tts_engine is shared


@pytest.mark.asyncio
async def test_vosk_without_a_model_is_unavailable_not_silent(tmp_path):
    provider = VoskProvider(str(tmp_path / "absent"))
    assert not provider.is_external
    with pytest.raises(ProviderUnavailable):
        await provider.transcribe(str(tmp_path / "a.wav"), "en")


def test_capture_without_any_library_is_an_unavailable_microphone():
    with patch.dict("sys.modules", {"speech_recognition": None, "sounddevice": None}):
        with pytest.raises(MicrophoneUnavailableError):
            capture_phrase_wav()
