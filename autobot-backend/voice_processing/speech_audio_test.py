# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the recognisers are given, and how long anything is waited for (#16807).

The SpeechRecognition library is stood in for: no requirements file declares it (#24379).
"""

import asyncio
import contextlib
import io
import sys
import threading
import types
import wave
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from media.audio.decode import MIN_WAV_RATE
from voice_processing import speech_detection, speech_recognition
from voice_processing.models import AudioInput
from voice_processing.providers import ProviderFailed
from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.speech_audio import UnstatedLengthError, speech_samples
from voice_processing.speech_detection import UNAVAILABLE, SpeechDetection
from voice_processing.speech_recognition import SpeechRecognitionEngine

RATE = 16_000
TIMESTAMPS = "voice_processing.speech_detection._speech_timestamps"


def _audio(data, *, channels: int = 1, width: int = 2, rate: int = RATE) -> AudioInput:
    return AudioInput(
        audio_id="t",
        audio_data=data,
        sample_rate=rate,
        duration=1.0,
        format="raw",
        channels=channels,
        timestamp=0.0,
        metadata={"sample_width": width},
    )


def _wav(frames: bytes, rate: int = RATE) -> bytes:
    """A mono 16-bit WAV file holding *frames*."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames)
    return buffer.getvalue()


def _placeholder_wav() -> bytes:
    """A WAV whose data size is still the streaming placeholder 0, with the samples after it."""
    built = _wav(b"\x00\x10" * 800)
    return built[:40] + bytes(4) + built[44:]


class _AudioData:
    def __init__(self, data, rate, width):
        self.data, self.rate, self.width = data, rate, width


@pytest.fixture
def library(monkeypatch):
    stand_in = types.ModuleType("speech_recognition")
    stand_in.AudioData = _AudioData
    stand_in.UnknownValueError = type("UnknownValueError", (Exception,), {})
    stand_in.RequestError = type("RequestError", (Exception,), {})
    stand_in.Recognizer = MagicMock
    monkeypatch.setitem(sys.modules, "speech_recognition", stand_in)
    return stand_in


def _engine(heard: list) -> SpeechRecognitionEngine:
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    engine.recognizer = MagicMock()
    engine._recognize_audio = AsyncMock(return_value=heard)
    return engine


_HALF = int(0.5 * 32768)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "audio",
    [
        _audio(np.tile(np.array([_HALF // 2, _HALF * 3 // 2], dtype=np.int16), 400).tobytes(), channels=2),
        _audio(bytes([192]) * 400, width=1),
        _audio(_wav(np.full(400, _HALF, dtype=np.int16).tobytes())),
        _audio(np.full((400, 2), 0.5, dtype=np.float32), channels=2),
    ],
    ids=["stereo", "8-bit", "WAV with a header", "stereo floats"],
)
async def test_the_recogniser_gets_16_bit_mono_and_only_sound(library, audio):
    engine = _engine([])
    await engine._perform_speech_recognition(audio, "en")
    sent = engine._recognize_audio.await_args.args[0]
    assert (sent.rate, sent.width) == (RATE, 2)
    values = np.frombuffer(sent.data, dtype=np.int16)
    assert values.size == 400  # one channel, and no header among the samples
    assert np.abs(values.astype(int) - _HALF).max() <= 2


def test_the_silence_filter_measures_stereo_as_mono():
    frames = np.tile(np.array([0.25, 0.75], dtype=np.float32), (RATE // 10, 1))
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    assert engine._signal_peak_rms(_audio(frames, channels=2)) == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_unreadable_audio_is_an_error_with_its_reason(library):
    with pytest.raises(ValueError, match="Unsupported or unreadable audio format"):
        await _engine([])._perform_speech_recognition(_audio(b"RIFFnot a wav"), "en")


@pytest.mark.asyncio
async def test_a_placeholder_length_is_not_audio_without_speech():
    with pytest.raises(UnstatedLengthError):
        speech_samples(_audio(_placeholder_wav()))
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    assert await engine._detect_speech_segments(_audio(_placeholder_wav())) == SpeechDetection(UNAVAILABLE)
    assert speech_samples(_audio(_wav(b""))).size == 0  # a bare header is genuinely empty


@pytest.mark.asyncio
async def test_the_provider_refuses_a_placeholder_length(library, tmp_path):
    path = tmp_path / "a.wav"
    await asyncio.to_thread(path.write_bytes, _placeholder_wav())
    provider = GenericProvider.__new__(GenericProvider)
    provider.engine = _engine([])
    with pytest.raises(ProviderFailed, match="states no audio length"):
        await provider.transcribe(str(path), "en")


@pytest.mark.parametrize(
    "audio",
    [
        _audio(_wav(b"\x00\x10" * 400, rate=MIN_WAV_RATE - 1)),
        _audio(b"\x00\x10" * 400, rate=MIN_WAV_RATE - 1),
        _audio(np.full(400, 0.5, dtype=np.float32), rate=MIN_WAV_RATE - 1),
    ],
    ids=["WAV header", "PCM", "floats"],
)
def test_a_rate_below_the_lowest_supported_one_is_refused_before_decoding(audio):
    with patch("voice_processing.speech_audio.decode_audio_bytes") as decode:
        with pytest.raises(ValueError, match="below the lowest supported one"):
            speech_samples(audio)
    decode.assert_not_called()


def test_the_lowest_supported_rate_is_read():
    frames = b"\x00\x10" * 400
    assert speech_samples(_audio(_wav(frames, rate=MIN_WAV_RATE))).size == 400 * RATE // MIN_WAV_RATE


@pytest.mark.asyncio
async def test_a_cut_off_file_is_as_long_as_the_audio_it_holds(tmp_path):
    path = tmp_path / "a.wav"
    whole = _wav(b"\x00\x10" * RATE)  # one second
    await asyncio.to_thread(path.write_bytes, whole[: len(whole) // 2])
    audio = await GenericProvider.__new__(GenericProvider)._load_audio_input(str(path))
    assert "load_error" not in audio.metadata
    assert audio.duration == pytest.approx(0.5, abs=0.01)


@contextlib.asynccontextmanager
async def _untracked(*_args, **_kwargs):
    yield MagicMock()


@pytest.mark.asyncio
async def test_a_scan_over_the_wait_limit_keeps_the_words(library, monkeypatch):
    monkeypatch.setenv("AUTOBOT_VAD_WAIT_SECONDS", "0.2")
    monkeypatch.setattr(speech_recognition, "get_task_tracker", lambda: types.SimpleNamespace(track_task=_untracked))
    release = threading.Event()
    engine = _engine([{"text": "open the settings page", "confidence": 0.7}])
    with patch(TIMESTAMPS, side_effect=lambda _samples: release.wait(10) and []):
        try:
            result = await engine.transcribe_audio(_audio(np.full(RATE, 0.05, dtype=np.float32)))
        finally:
            release.set()
    assert result.transcription == "open the settings page"
    assert result.metadata["speech_detection"] == UNAVAILABLE


@contextlib.asynccontextmanager
async def _busy_scanner():
    """The scanner thread held by other work until the block ends, then drained."""
    release = threading.Event()
    speech_detection._scanner.submit(release.wait, 10)
    try:
        yield
    finally:
        await asyncio.sleep(0.05)  # a cancellation reaches the scanner's queue a few loop turns later
        release.set()
        await asyncio.get_running_loop().run_in_executor(speech_detection._scanner, lambda: None)


@pytest.mark.asyncio
async def test_a_scan_given_up_while_queued_never_runs(monkeypatch):
    monkeypatch.setenv("AUTOBOT_VAD_WAIT_SECONDS", "0.2")
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    with patch(TIMESTAMPS, return_value=[]) as model:
        async with _busy_scanner():
            detection = await engine._detect_speech_segments(_audio(np.zeros(RATE, dtype=np.float32)))
    assert detection == SpeechDetection(UNAVAILABLE)
    model.assert_not_called()


@pytest.mark.asyncio
async def test_a_failed_recognition_takes_its_queued_scan_with_it(monkeypatch):
    monkeypatch.setattr(speech_recognition, "get_task_tracker", lambda: types.SimpleNamespace(track_task=_untracked))

    async def fail_once_the_scan_is_queued(*_args):
        await asyncio.sleep(0.2)
        raise ProviderFailed("outage")

    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    engine.recognizer = MagicMock()
    engine._perform_speech_recognition = fail_once_the_scan_is_queued
    with patch(TIMESTAMPS, return_value=[]) as model:
        async with _busy_scanner():
            with pytest.raises(ProviderFailed):
                await engine.transcribe_audio(_audio(np.zeros(RATE, dtype=np.float32)))
    model.assert_not_called()


def test_the_external_recogniser_has_a_time_limit(library, monkeypatch):
    monkeypatch.setenv("AUTOBOT_STT_EXTERNAL_TIMEOUT_SECONDS", "7")
    assert SpeechRecognitionEngine(use_google=True).recognizer.operation_timeout == 7.0


@pytest.mark.asyncio
async def test_a_timed_out_recogniser_is_a_failure_not_silence(library, monkeypatch, tmp_path):
    monkeypatch.setattr(speech_recognition, "assert_egress_policy", AsyncMock())
    monkeypatch.setattr(speech_recognition, "get_task_tracker", lambda: types.SimpleNamespace(track_task=_untracked))
    path = tmp_path / "a.wav"
    await asyncio.to_thread(path.write_bytes, _wav(b"\x00\x10" * 800))
    provider = GenericProvider()
    provider.engine.recognizer.recognize_google.side_effect = TimeoutError("timed out")
    with patch(TIMESTAMPS, return_value=[]), pytest.raises(ProviderFailed, match="TimeoutError"):
        await provider.transcribe(str(path), "en")
    provider.engine.recognizer.recognize_sphinx.assert_not_called()
