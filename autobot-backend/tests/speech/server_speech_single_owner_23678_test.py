# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The server microphone and speakers capture and play; the shared owners do the speech (#23678, #18229)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.http_egress_guard import EgressBlockedError
from services.tts_client import TTSWorkerUnavailable
from voice_interface import VoiceInterface
from voice_processing.providers import ProviderTranscription, TranscriptSegment
from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.providers.sphinx_provider import SphinxProvider
from voice_processing.speech_recognition import SpeechRecognitionEngine

_CAPTURE = "media.audio.microphone.capture_phrase_wav"
_REGISTRY = "voice_processing.providers.get_speech_provider_registry"
_PLAY = "media.audio.playback.play_audio"
_CLIENT = "services.tts_client.get_tts_client"
_OFFLINE = "voice_interface.get_offline_speech_engine"
_REFUSED = AsyncMock(side_effect=EgressBlockedError("refused"))


@pytest.fixture
def interface(tmp_path):
    return VoiceInterface(str(tmp_path / "absent.yaml"))


def _registry(text: str) -> MagicMock:
    segments = [TranscriptSegment(text, 0.0, 1.0, 0.9)] if text else []
    registry = MagicMock()
    registry.transcribe_with_fallback = AsyncMock(return_value=ProviderTranscription(None, segments))
    return registry


def _client(**synthesize) -> MagicMock:
    client = MagicMock()
    client.synthesize = AsyncMock(**synthesize)
    return client


@pytest.mark.asyncio
async def test_the_captured_phrase_is_transcribed_by_the_provider_registry(interface):
    registry = _registry("open the browser")
    with patch(_CAPTURE, return_value=b"RIFF"), patch(_REGISTRY, return_value=registry):
        result = await interface.listen_and_convert_to_text()
    assert (result["status"], result["text"]) == ("success", "open the browser")
    assert registry.transcribe_with_fallback.await_args.args[1] == "en"


@pytest.mark.asyncio
async def test_silence_is_no_match(interface):
    with patch(_CAPTURE, return_value=b"RIFF"), patch(_REGISTRY, return_value=_registry("")):
        assert (await interface.listen_and_convert_to_text())["status"] == "no_match"


@pytest.mark.asyncio
async def test_a_failing_registry_is_an_error_that_does_not_quote_the_exception(interface):
    registry = MagicMock()
    registry.transcribe_with_fallback = AsyncMock(side_effect=RuntimeError("internal detail"))
    with patch(_CAPTURE, return_value=b"RIFF"), patch(_REGISTRY, return_value=registry):
        result = await interface.listen_and_convert_to_text()
    assert result["status"] == "error"
    assert "internal detail" not in result["message"]


@pytest.mark.asyncio
async def test_playback_plays_the_speech_clients_audio(interface):
    client = _client(return_value=b"WAV")
    with patch(_CLIENT, return_value=client), patch(_PLAY, return_value=True) as play, patch(_OFFLINE) as offline:
        assert (await interface.speak_text("hello"))["status"] == "success"
    play.assert_called_once_with(b"WAV")
    offline.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["worker", "device"])
async def test_the_offline_engine_is_the_only_fallback(interface, failure):
    answer = {"side_effect": TTSWorkerUnavailable("503")} if failure == "worker" else {"return_value": b"WAV"}
    with patch(_CLIENT, return_value=_client(**answer)), patch(_PLAY, return_value=False), patch(_OFFLINE) as offline:
        assert (await interface.speak_text("hello"))["status"] == "success"
    offline.return_value.speak.assert_called_once_with("hello", 150, 1.0)


@pytest.mark.asyncio
async def test_busy_playback_starts_no_other_engine(interface):
    client = _client(return_value=b"WAV")
    with patch(_CLIENT, return_value=client), patch(_PLAY, return_value=None), patch(_OFFLINE) as offline:
        assert (await interface.speak_with_fallback("hello"))["status"] == "busy"
    offline.assert_not_called()


@pytest.mark.parametrize("preferred", ["pyttsx3", "coqui", "unknown"])
def test_gtts_is_never_an_automatic_fallback(interface, preferred):
    interface.preferred_tts = preferred
    assert "gtts" not in [name for name, _ in interface._get_tts_backend_priority()]


def test_contrast_gtts_is_offered_when_the_user_chose_it(interface):
    interface.preferred_tts = "gtts"
    assert interface._get_tts_backend_priority()[0][0] == "gtts"


@pytest.mark.asyncio
async def test_a_refused_egress_policy_sends_no_text_to_gtts(interface):
    with (
        patch("services.reserve_speech.assert_egress_policy", _REFUSED),
        patch("services.reserve_speech._gtts_blocking") as send,
    ):
        assert (await interface._speak_gtts("secret"))["status"] == "error"
    send.assert_not_called()


def _engine(sphinx_text: list, use_google: bool = True) -> SpeechRecognitionEngine:
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    engine.use_google = use_google
    engine.recognizer = MagicMock()
    engine._try_google_recognition = MagicMock(return_value=[])
    engine._try_sphinx_recognition = MagicMock(return_value=sphinx_text)
    return engine


@pytest.mark.asyncio
async def test_a_refused_egress_policy_sends_no_audio_to_google():
    engine = _engine([])
    with patch("voice_processing.speech_recognition.assert_egress_policy", _REFUSED):
        assert await engine._recognize_audio(object(), "en") == []
    engine._try_google_recognition.assert_not_called()


@pytest.mark.asyncio
async def test_a_refused_egress_policy_still_uses_offline_sphinx():
    engine = _engine([{"text": "hi"}])
    with patch("voice_processing.speech_recognition.assert_egress_policy", _REFUSED):
        assert await engine._recognize_audio(object(), "en") == [{"text": "hi"}]
    engine._try_google_recognition.assert_not_called()


@pytest.mark.asyncio
async def test_an_engine_nobody_chose_google_for_stays_local():
    """Owner rulings of 2026-10-30/31 on #18229: audio leaves only when the user chose an external provider."""
    engine = _engine([{"text": "hi"}], use_google=False)
    assert await engine._recognize_audio(object(), "en") == [{"text": "hi"}]
    engine._try_google_recognition.assert_not_called()


def test_the_generic_provider_is_external_and_the_sphinx_provider_is_not():
    """Same ruling: Generic has no automatic-fallback exception left."""
    assert GenericProvider.is_external
    assert not SphinxProvider.is_external
    assert not SpeechRecognitionEngine().use_google
    assert GenericProvider().engine.use_google and not SphinxProvider().engine.use_google


@pytest.mark.parametrize(("configured", "warned"), [("google", True), ("vosk", False), ("", False)])
def test_a_configured_google_preference_is_reported_as_having_no_effect(tmp_path, caplog, configured, warned):
    config = tmp_path / "config.yaml"
    config.write_text(f'voice_interface:\n  preferred_stt: "{configured}"\n', encoding="utf-8")
    VoiceInterface(str(config))
    assert ("no longer has an effect" in caplog.text) is warned
