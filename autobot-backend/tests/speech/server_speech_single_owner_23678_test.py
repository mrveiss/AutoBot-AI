# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The server microphone and speakers capture and play; the shared owners do the speech (#23678, #18229).

The offline speech engine, Vosk, microphone capture and the voice processing system use those owners too.
The providers are registered at startup, apart from the transcriber."""

import ast
import asyncio
import sys
import threading
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from autobot_shared.http_egress_guard import EgressBlockedError
from initialization import speech_startup
from media.audio.microphone import MicrophoneTimeoutError, MicrophoneUnavailableError, capture_phrase_wav
from services.offline_speech import OfflineSpeechEngine, OfflineSpeechUnavailable
from services.tts_client import TTSWorkerUnavailable
from voice_interface import VoiceInterface
from voice_processing.models import AudioInput
from voice_processing.providers import (
    ProviderTranscription,
    ProviderUnavailable,
    SpeechProviderRegistry,
    TranscriptSegment,
)
from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.providers.sphinx_provider import SphinxProvider
from voice_processing.providers.vosk_provider import VoskProvider
from voice_processing.registry_recognition import RegistryRecognitionEngine, write_wav
from voice_processing.speech_detection import RAN, SpeechDetection
from voice_processing.speech_recognition import SpeechRecognitionEngine
from voice_processing.synthesis.offline import OfflineSpeechSynthesis
from voice_processing.system import VoiceProcessingSystem
from voice_processing.types import SpeechQuality

_CAPTURE = "media.audio.microphone.capture_phrase_wav"
_REGISTRY = "voice_processing.providers.get_speech_provider_registry"
_REGISTRY_INIT = "voice_processing.providers.registry_init"
_PLAY = "media.audio.playback.play_audio"
_CLIENT = "services.tts_client.get_tts_client"
_OFFLINE = "voice_processing.synthesis.offline.get_offline_speech_engine"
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
    assert registry.transcribe_with_fallback.await_args.args[1] == "auto"


@pytest.mark.asyncio
async def test_a_set_speech_language_is_the_one_asked_for(tmp_path):
    saved = "voice_interface:\n  stt_language: lv-LV\n"
    await asyncio.to_thread((tmp_path / "config.yaml").write_text, saved, encoding="utf-8")
    registry = _registry("labdien")
    with patch(_CAPTURE, return_value=b"RIFF"), patch(_REGISTRY, return_value=registry):
        await VoiceInterface(str(tmp_path / "config.yaml")).listen_and_convert_to_text()
    assert registry.transcribe_with_fallback.await_args.args[1] == "lv"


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
@pytest.mark.parametrize("failure", ["worker", "device", "not configured"])
async def test_no_other_engine_speaks_when_the_chosen_one_cannot(interface, monkeypatch, failure):
    if failure == "not configured":
        monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", "")
    answer = {"side_effect": TTSWorkerUnavailable("503")} if failure == "worker" else {"return_value": b"WAV"}
    with patch(_CLIENT, return_value=_client(**answer)), patch(_PLAY, return_value=False), patch(_OFFLINE) as offline:
        assert (await interface.speak_text("hello"))["status"] == "error"
    offline.assert_not_called()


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


@pytest.mark.asyncio
async def test_the_offline_engine_applies_rate_and_volume_on_every_call():
    driver = MagicMock()
    with patch.dict("sys.modules", {"pyttsx3": MagicMock(init=MagicMock(return_value=driver))}):
        engine = OfflineSpeechEngine()
        await engine.speak("hi", 120, 0.5)
    assert [call.args for call in driver.setProperty.call_args_list] == [("rate", 120), ("volume", 0.5)]
    driver.say.assert_called_once_with("hi")


@pytest.mark.asyncio
async def test_a_host_without_the_offline_engine_says_so():
    with patch.dict("sys.modules", {"pyttsx3": None}):
        engine = OfflineSpeechEngine()
        assert not engine.available
        with pytest.raises(OfflineSpeechUnavailable):
            await engine.synthesize_wav("hi")


@pytest.mark.parametrize("failure", [RuntimeError("eSpeak is not installed"), OSError("no library")])
@pytest.mark.asyncio
async def test_a_host_without_a_speech_driver_answers_not_available(failure):
    """#24150: pyttsx3 installs on any host; a missing driver shows only when the engine is first asked for."""
    library = MagicMock(init=MagicMock(side_effect=failure))
    with patch.dict("sys.modules", {"pyttsx3": library}):
        engine = OfflineSpeechEngine()
        library.init.assert_not_called()  # nothing loads the driver at startup
        assert not engine.available
        with pytest.raises(OfflineSpeechUnavailable):
            await engine.synthesize_wav("hi")
    library.init.assert_called_once_with()


def test_the_media_requirements_declare_the_offline_engine():
    """#24150: the driver tests stand pyttsx3 in, so only this one reads that an install brings it."""
    declared = (Path(__file__).resolve().parents[2] / "requirements-media.txt").read_text(encoding="utf-8")
    assert [line for line in declared.splitlines() if line.split("#")[0].strip().startswith("pyttsx3")]


def test_the_offline_provider_uses_the_shared_offline_engine():
    shared = MagicMock(available=True)
    with patch(_OFFLINE, return_value=shared):
        assert OfflineSpeechSynthesis().installed()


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


def test_a_status_read_does_not_wait_for_speech_and_a_hung_engine_refuses_later_calls(monkeypatch):
    monkeypatch.setenv("AUTOBOT_OFFLINE_SPEECH_WAIT_SECONDS", "0.1")
    engine = OfflineSpeechEngine()
    engine._engine = MagicMock()
    with engine._lock:  # a call that never returns
        assert engine.available
        with pytest.raises(OfflineSpeechUnavailable):
            engine.speak("hello")


def test_the_sounddevice_path_honours_the_timeout():
    stream = MagicMock()
    stream.read.side_effect = lambda frames: (np.zeros((frames, 1), dtype="int16"), False)
    sounddevice = MagicMock()
    sounddevice.InputStream.return_value.__enter__.return_value = stream
    with patch.dict("sys.modules", {"speech_recognition": None, "sounddevice": sounddevice}):
        with pytest.raises(MicrophoneTimeoutError):
            capture_phrase_wav(timeout=0.5)
    assert stream.read.call_count == 5


def test_the_block_before_the_first_sound_is_kept():
    blocks = iter([np.full((1600, 1), 1, dtype="int16"), np.full((1600, 1), 9000, dtype="int16")])
    stream = MagicMock()
    stream.read.side_effect = lambda frames: (next(blocks, np.zeros((frames, 1), dtype="int16")), False)
    sounddevice = MagicMock()
    sounddevice.InputStream.return_value.__enter__.return_value = stream
    with patch.dict("sys.modules", {"speech_recognition": None, "sounddevice": sounddevice}):
        wav = capture_phrase_wav(timeout=1, phrase_time_limit=1)
    assert np.frombuffer(wav[44:], dtype="<i2")[[0, 1600]].tolist() == [1, 9000]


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


def test_refused_samples_leave_no_file(tmp_path):
    path = tmp_path / "a.wav"
    with pytest.raises(ValueError):
        write_wav(_input(np.array([1, 2], dtype=np.int16)), str(path))
    assert not path.exists()


def test_without_the_speech_library_the_registry_text_is_still_filtered_and_reported():
    engine = RegistryRecognitionEngine()
    engine.recognizer = None
    heard = {"transcription": "Subtitles by the Amara.org community", "confidence": 0.9, "language": "en"}
    filtered = engine._discard_silence_artifacts(heard, _input(np.full(1600, 0.5, dtype=np.float32)))
    assert filtered["transcription"] == "" and filtered["silence_artifact_discarded"] is True
    result = engine._build_recognition_result(
        _input(b""), {**filtered, "alternatives": []}, SpeechDetection(RAN), SpeechQuality.GOOD, 0.0, 0.0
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


@pytest.mark.parametrize("chosen, expected", [(True, True), (False, False)])
def test_only_a_chosen_external_provider_counts_and_it_is_not_asked(chosen, expected):
    cloud = MagicMock(is_external=True)
    registry = SpeechProviderRegistry()
    registry.register("en", cloud)
    registry.declare_opt_in(cloud, lambda: chosen)
    assert _status_with(registry) is expected
    cloud.is_available.assert_not_called()


@pytest.mark.asyncio
async def test_registers_once_off_the_event_loop_with_the_transcriber_disabled(monkeypatch):
    monkeypatch.setenv("TRANSCRIBER_ENABLED", "false")
    threads = []
    stub = SimpleNamespace(initialize_providers=lambda: threads.append(threading.get_ident()))
    monkeypatch.setitem(sys.modules, _REGISTRY_INIT, stub)
    await speech_startup.register_speech_providers()
    assert len(threads) == 1 and threads[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_a_failed_registration_is_logged_and_does_not_stop_startup(monkeypatch):
    def fail():
        raise RuntimeError("no vault")

    monkeypatch.setitem(sys.modules, _REGISTRY_INIT, SimpleNamespace(initialize_providers=fail))
    with patch.object(speech_startup.logger, "error") as error:
        await speech_startup.register_speech_providers()
    error.assert_called_once()


def test_startup_runs_it_once_as_its_own_step():
    tree = ast.parse(Path(speech_startup.__file__).with_name("lifespan.py").read_text(encoding="utf-8"))
    callers = [
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.AsyncFunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "register_speech_providers"
    ]
    assert callers == ["initialize_critical_services"]


@pytest.mark.parametrize(
    ("preferred", "order"),
    [
        ("pyttsx3", ["pyttsx3"]),
        ("unknown", ["pyttsx3"]),
        ("coqui", ["coqui"]),
        ("gtts", ["gtts"]),
    ],
)
def test_speak_with_fallback_uses_one_engine_the_one_the_setting_names(interface, preferred, order):
    interface.preferred_tts = preferred
    assert [name for name, _ in interface._get_tts_backend_priority()] == order
