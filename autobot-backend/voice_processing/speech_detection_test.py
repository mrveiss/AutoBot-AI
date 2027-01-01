# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Server-side speech detection replaces the whole-recording placeholder (#16807).

Silence, noise and very short audio run the real Silero model. Where a segment is expected the model is faked, so
these tests make no claim about how well it hears speech: the repository holds no speech sample.
"""

import asyncio
import contextlib
import io
import logging
import sys
import threading
import types
import wave
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from autobot_shared.logging_once import reset_log_once
from voice_processing import speech_detection, speech_recognition
from voice_processing.models import AudioInput, SpeechRecognitionResult
from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.registry_recognition import RegistryRecognitionEngine
from voice_processing.speech_audio import wav_bytes
from voice_processing.speech_detection import (
    RAN,
    SKIPPED,
    UNAVAILABLE,
    SpeechDetection,
    SpeechDetectionUnavailable,
    detect_speech,
)
from voice_processing.speech_recognition import SpeechRecognitionEngine
from voice_processing.types import SpeechQuality

RATE = 16_000
TIMESTAMPS = "voice_processing.speech_detection._speech_timestamps"


def _audio(data, *, rate: int = RATE, channels: int = 1, metadata: dict | None = None) -> AudioInput:
    return AudioInput(
        audio_id="t",
        audio_data=data,
        sample_rate=rate,
        duration=2.0,
        format="raw",
        channels=channels,
        timestamp=0.0,
        metadata=metadata or {},
    )


def _silence(seconds: float) -> np.ndarray:
    return np.zeros(int(RATE * seconds), dtype=np.float32)


def _audible(seconds: float) -> np.ndarray:
    """A level well above the silence floor, so that the words heard in it are kept."""
    return np.full(int(RATE * seconds), 0.05, dtype=np.float32)


@pytest.mark.asyncio
async def test_silence_has_no_speech():
    assert await detect_speech(_audio(_silence(2.0))) == SpeechDetection(RAN)


@pytest.mark.asyncio
async def test_noise_well_above_the_silence_floor_has_no_speech():
    noise = np.random.default_rng(16807).normal(0.0, 0.05, RATE * 2).astype(np.float32)
    assert await detect_speech(_audio(noise)) == SpeechDetection(RAN)


@pytest.mark.asyncio
@pytest.mark.parametrize("samples", [1, 160, RATE // 20])
async def test_very_short_audio_has_no_speech(samples):
    assert await detect_speech(_audio(np.full(samples, 0.5, dtype=np.float32))) == SpeechDetection(RAN)


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [b"", np.zeros(0, dtype=np.float32)])
async def test_empty_audio_does_not_reach_the_model(data):
    with patch(TIMESTAMPS, side_effect=AssertionError("model called")):
        assert await detect_speech(_audio(data)) == SpeechDetection(RAN)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over, within",
    [(_silence(1.5), _silence(1.0)), (b"\x00" * (RATE * 3), b"\x00" * (RATE * 2))],
    ids=["float samples", "raw PCM"],
)
async def test_audio_over_the_maximum_is_neither_converted_nor_scanned(monkeypatch, over, within):
    monkeypatch.setenv("AUTOBOT_VAD_MAX_SECONDS", "1")
    with (
        patch(TIMESTAMPS, side_effect=AssertionError("model called")),
        patch("voice_processing.speech_audio.speech_samples", side_effect=AssertionError("decoded")),
    ):
        assert await detect_speech(_audio(over)) == SpeechDetection(SKIPPED)
    with patch(TIMESTAMPS, return_value=[]) as model:
        assert await detect_speech(_audio(within)) == SpeechDetection(RAN)
    model.assert_called_once()


@pytest.mark.asyncio
async def test_scans_run_on_the_one_detection_thread():
    threads = []
    with patch(TIMESTAMPS, side_effect=lambda _samples: threads.append(threading.current_thread().name) or []):
        await asyncio.gather(*(detect_speech(_audio(_silence(0.1))) for _ in range(3)))
    assert threads == ["speech-detection_0"] * 3


def _level_detector(samples, model, *, threshold, sampling_rate, min_silence_duration_ms):
    """A model stand-in that answers from what it is given: "speech" is a window as loud as the test tone."""
    import torch

    assert (samples.dtype, samples.dim(), sampling_rate) == (torch.float32, 1, RATE)
    assert (threshold, min_silence_duration_ms) == (speech_detection.SPEECH_THRESHOLD, 800)
    loud = [
        start
        for start in range(0, len(samples) - 159, 160)
        if 0.25 < float(samples[start : start + 160].pow(2).mean().sqrt()) < 0.5
    ]
    return [{"start": loud[0], "end": loud[-1] + 160}] if loud else []


@pytest.mark.asyncio
@pytest.mark.parametrize("source_rate", [8_000, RATE, 44_100])
async def test_the_model_hears_the_recording_at_its_own_scale_and_rate(monkeypatch, source_rate):
    """A tone from 0.5 s to 1.0 s in 16-bit PCM: wrong scaling, rate or type moves or loses the segment."""
    fake = types.SimpleNamespace(load_silero_vad=lambda onnx: object(), get_speech_timestamps=_level_detector)
    monkeypatch.setattr(speech_detection, "_model", None)
    monkeypatch.setitem(sys.modules, "silero_vad", fake)
    moments = np.arange(source_rate * 2) / source_rate
    tone = 0.5 * np.sin(2 * np.pi * 400 * moments) * ((moments >= 0.5) & (moments < 1.0))
    found = await detect_speech(_audio((tone * 32767).astype(np.int16).tobytes(), rate=source_rate))
    assert found.status == RAN
    [segment] = found.segments
    assert (segment["start_time"], segment["end_time"]) == pytest.approx((0.5, 1.0), abs=0.02)


def test_loading_the_model_keeps_the_torch_thread_count(monkeypatch):
    import torch

    def load_like_silero(onnx):
        torch.set_num_threads(1)  # what importing silero_vad does
        return object()

    monkeypatch.setattr(speech_detection, "_model", None)
    monkeypatch.setitem(sys.modules, "silero_vad", types.SimpleNamespace(load_silero_vad=load_like_silero))
    before = torch.get_num_threads()
    torch.set_num_threads(2)
    try:
        speech_detection._load_model()
        assert torch.get_num_threads() == 2
    finally:
        torch.set_num_threads(before)


@pytest.mark.asyncio
async def test_segments_are_reported_in_seconds():
    found = [{"start": RATE // 2, "end": RATE}, {"start": RATE * 2, "end": RATE * 3}]
    with patch(TIMESTAMPS, return_value=found):
        detection = await detect_speech(_audio(_silence(3.0)))
    assert detection.segments == [
        {"start_time": 0.5, "end_time": 1.0, "type": "speech"},
        {"start_time": 2.0, "end_time": 3.0, "type": "speech"},
    ]


@pytest.mark.asyncio
async def test_stereo_pcm_bytes_reach_the_model_as_mono():
    frames = np.zeros((RATE, 2), dtype=np.int16).tobytes()
    with patch(TIMESTAMPS, return_value=[]) as model:
        await detect_speech(_audio(frames, channels=2, metadata={"sample_width": 2}))
    assert model.call_args.args[0].shape == (RATE,)


def test_pcm_keeps_the_sample_width_of_its_source():
    built = wav_bytes(_audio(b"\x00" * 300, metadata={"sample_width": 3}))
    with wave.open(io.BytesIO(built)) as wav:
        assert (wav.getsampwidth(), wav.getnframes()) == (3, 100)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [np.array([np.nan], dtype=np.float32), np.array([1, 2], dtype=np.int16), "text", b"RIFFnot a wav"],
)
async def test_bad_input_is_refused(data):
    with pytest.raises(ValueError):
        await detect_speech(_audio(data))


def _result_of(detection: SpeechDetection) -> SpeechRecognitionResult:
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    engine.recognizer = None
    heard = {"transcription": "", "confidence": 0.0, "language": "en", "alternatives": []}
    return engine._build_recognition_result(_audio(b""), heard, detection, SpeechQuality.GOOD, 0.0, 0.0)


@pytest.mark.parametrize("status", [RAN, SKIPPED, UNAVAILABLE])
def test_the_result_says_whether_detection_ran(status):
    built = _result_of(SpeechDetection(status))
    assert (built.speech_segments, built.metadata["speech_detection"]) == ([], status)


@pytest.mark.asyncio
async def test_engine_returns_no_segments_for_silence_not_the_whole_recording():
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    assert await engine._detect_speech_segments(_audio(_silence(2.0))) == SpeechDetection(RAN)


def _warnings(caplog) -> list:
    return [r for r in caplog.records if r.levelno == logging.WARNING and r.pathname.endswith("speech_recognition.py")]


@pytest.mark.asyncio
async def test_a_failed_detection_is_logged_with_its_traceback(caplog):
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    with patch(TIMESTAMPS, side_effect=RuntimeError("model broke")):
        detection = await engine._detect_speech_segments(_audio(_silence(1.0)))
    assert detection == SpeechDetection(UNAVAILABLE)
    [record] = _warnings(caplog)
    assert str(record.exc_info[1]) == "model broke"


@pytest.mark.asyncio
async def test_a_missing_package_is_warned_about_once(monkeypatch, caplog):
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    monkeypatch.setattr(speech_detection, "_model", None)
    monkeypatch.setitem(sys.modules, "silero_vad", None)
    reset_log_once(speech_recognition.logger)
    for _request in range(3):
        assert await engine._detect_speech_segments(_audio(_silence(1.0))) == SpeechDetection(UNAVAILABLE)
    assert len(_warnings(caplog)) == 1


@pytest.mark.asyncio
async def test_missing_package_raises_unavailable(monkeypatch):
    monkeypatch.setattr(speech_detection, "_model", None)
    monkeypatch.setitem(sys.modules, "silero_vad", None)
    with pytest.raises(SpeechDetectionUnavailable):
        await detect_speech(_audio(_silence(1.0)))


def _local_engine(engine_class):
    engine = engine_class.__new__(engine_class)
    engine.recognizer = MagicMock()
    engine._convert_to_audio_data = MagicMock()
    heard = [{"text": "open the settings page", "confidence": 0.7, "engine": "sphinx"}]
    engine._try_sphinx_recognition = MagicMock(return_value=heard)
    return engine


@contextlib.asynccontextmanager
async def _untracked(*_args, **_kwargs):
    yield MagicMock()


@pytest.mark.asyncio
async def test_a_command_heard_through_a_provider_is_scanned_once(monkeypatch):
    # Imported first: on its first import it registers into whatever get_speech_provider_registry returns.
    from voice_processing.providers import registry_init  # noqa: F401

    provider = GenericProvider.__new__(GenericProvider)
    provider.engine = _local_engine(SpeechRecognitionEngine)

    async def through_the_provider(path, language):
        return types.SimpleNamespace(segments=await provider.transcribe(path, language))

    registry = types.SimpleNamespace(transcribe_with_fallback=through_the_provider)
    monkeypatch.setattr("voice_processing.providers.get_speech_provider_registry", lambda: registry)
    monkeypatch.setattr(speech_recognition, "get_task_tracker", lambda: types.SimpleNamespace(track_task=_untracked))
    with patch(TIMESTAMPS, return_value=[{"start": 0, "end": RATE}]) as model:
        result = await _local_engine(RegistryRecognitionEngine).transcribe_audio(_audio(_audible(2.0)))
    assert result.transcription == "open the settings page"
    assert result.metadata["speech_detection"] == RAN
    assert result.speech_segments == [{"start_time": 0.0, "end_time": 1.0, "type": "speech"}]
    model.assert_called_once()


def _recognised(segments: list, text: str = "hello") -> SpeechRecognitionResult:
    return SpeechRecognitionResult(
        audio_id="t",
        transcription=text,
        confidence=0.8,
        language="en",
        alternative_transcriptions=[],
        speech_segments=segments,
        audio_quality=SpeechQuality.GOOD,
        noise_level=0.0,
        processing_time=0.0,
        metadata={},
    )


@pytest.mark.parametrize(
    "found, times",
    [
        ([{"start_time": 0.5, "end_time": 1.0}, {"start_time": 2.0, "end_time": 3.0}], (0.5, 3.0)),
        ([], (0.0, 4.0)),
    ],
)
def test_provider_returns_the_text_once(found, times):
    provider = GenericProvider.__new__(GenericProvider)
    segments = provider._convert_to_segments(_recognised(found), 4.0)
    assert [(s.text, s.start_time, s.end_time) for s in segments] == [("hello", *times)]


def test_provider_returns_nothing_for_an_empty_transcript():
    provider = GenericProvider.__new__(GenericProvider)
    assert provider._convert_to_segments(_recognised([], text=" "), 4.0) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("use_google", "expected"), [(False, ["sphinx"]), (True, ["google", "sphinx"])])
async def test_recognisers_do_not_run_on_the_event_loop(use_google, expected):
    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    engine.use_google = use_google
    ran = []

    def _recogniser(name):
        def _run(*_args, **_kwargs):
            ran.append((name, threading.current_thread() is threading.main_thread()))
            return []

        return _run

    module = "voice_processing.speech_recognition"
    with (
        patch.object(engine, "_try_sphinx_recognition", _recogniser("sphinx")),
        patch.object(engine, "_try_google_recognition", _recogniser("google")),
        patch(f"{module}.assert_egress_policy", new=AsyncMock()),
        patch(f"{module}.confirm_still_chosen"),
    ):
        assert await engine._recognize_audio(object(), "en") == []
    assert ran == [(name, False) for name in expected]


@pytest.mark.asyncio
async def test_nothing_queues_between_the_choice_check_and_the_send():
    """With one worker thread, work queued by the check runs before the send unless both are one thread job."""
    pool = ThreadPoolExecutor(max_workers=1)
    asyncio.get_running_loop().set_default_executor(pool)
    events = []

    def check(_name):
        events.append("check")
        pool.submit(events.append, "other work")

    def send(*_args):
        events.append("send")
        return [{"text": "hi"}]

    engine = SpeechRecognitionEngine.__new__(SpeechRecognitionEngine)
    engine.use_google = True
    engine._try_google_recognition = send
    module = "voice_processing.speech_recognition"
    with (
        patch(f"{module}.assert_egress_policy", new=AsyncMock()),
        patch(f"{module}.confirm_still_chosen", check),
    ):
        assert await engine._recognize_audio(object(), "en") == [{"text": "hi"}]
    assert events[:2] == ["check", "send"]


@pytest.mark.parametrize(("found", "nothing"), [([], True), ([{"start": 0, "end": RATE}], False)])
def test_the_blocking_check_reports_no_speech_only_after_a_scan(found, nothing):
    with patch(TIMESTAMPS, return_value=found):
        assert speech_detection.finds_no_speech(_audible(1.0)) is nothing


@pytest.mark.parametrize("failure", [SpeechDetectionUnavailable("no package"), RuntimeError("scan")])
def test_the_blocking_check_claims_nothing_when_it_cannot_scan(failure):
    with patch(TIMESTAMPS, side_effect=failure):
        assert speech_detection.finds_no_speech(_audible(1.0)) is False


def test_the_blocking_check_gives_up_on_a_scan_that_does_not_answer(monkeypatch):
    monkeypatch.setenv("AUTOBOT_VAD_WAIT_SECONDS", "0.01")
    release = threading.Event()
    with patch(TIMESTAMPS, side_effect=lambda _samples: release.wait() and []):
        try:
            assert speech_detection.finds_no_speech(_audible(1.0)) is False
        finally:
            release.set()
            speech_detection._scanner.submit(lambda: None).result()  # the scan has ended before the patch does
