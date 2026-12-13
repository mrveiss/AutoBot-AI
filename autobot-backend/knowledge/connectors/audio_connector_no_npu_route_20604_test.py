# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The audio connector never calls a transcription route no worker serves (#20604).

``NPUClient.transcribe_audio`` used to POST to ``/whisper/transcribe``; no NPU
worker serves it, so the connector's first attempt always failed before falling
back to CPU. The owner chose not to build the route: the connector and the client
now use the pinned pipeline in ``media.audio.pipeline``, shared with
``/voice/transcribe`` and the transcriber. The HTTP boundary is observed at
``aiohttp.ClientSession._request``, the single point every aiohttp call passes.
"""

import asyncio
import threading
import wave
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import numpy as np
import pytest

from knowledge.connectors.audio_connector import AudioConnector, _source_peak_rms
from knowledge.connectors.models import ConnectorConfig
from media.audio.pipeline import WhisperTranscription
from services.npu_client import NPUClient

_TEXT = "the quarterly report is ready for review"


def _connector() -> AudioConnector:
    cfg = ConnectorConfig(
        connector_id="c-20604",
        connector_type="audio",
        name="audio",
        config={"sources": [], "language": "en"},
    )
    return AudioConnector(cfg)


def _pipeline_result() -> WhisperTranscription:
    return WhisperTranscription(text=_TEXT, language="en", chunks=[])


def _wav(path, amplitude: float, seconds: float = 1.0, rate: int = 16000) -> str:
    """Write a mono 16-bit tone of *amplitude* (0 = digital silence) to *path*."""
    t = np.arange(int(rate * seconds)) / rate
    pcm = (amplitude * 32767 * np.sin(2 * np.pi * 220 * t)).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm.tobytes())
    return str(path)


def _urls(request: AsyncMock) -> list[str]:
    return [str(call.args[1]) for call in request.await_args_list]


@pytest.mark.asyncio
async def test_connector_transcribes_through_the_pipeline_with_no_http_request():
    request = AsyncMock(side_effect=AssertionError("HTTP request issued"))
    with (
        patch.object(aiohttp.ClientSession, "_request", request),
        patch("media.audio.pipeline.get_whisper_pipeline", return_value=MagicMock()),
        patch("media.audio.pipeline.transcribe_path", return_value=_pipeline_result()) as run,
    ):
        transcript = await _connector()._run_transcription("/tmp/a.wav")
    assert transcript == _TEXT
    run.assert_called_once()
    assert run.call_args.args[1] == "/tmp/a.wav"
    assert run.call_args.kwargs["language"] == "en"
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_client_method_transcribes_through_the_pipeline_with_no_http_request():
    request = AsyncMock(side_effect=AssertionError("HTTP request issued"))
    with (
        patch.object(aiohttp.ClientSession, "_request", request),
        patch("media.audio.pipeline.get_whisper_pipeline", return_value=MagicMock()),
        patch("media.audio.pipeline.transcribe_path", return_value=_pipeline_result()),
    ):
        assert await NPUClient().transcribe_audio("/tmp/a.wav") == _TEXT
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_connector_falls_back_to_cpu_without_any_http_request_when_pipeline_is_absent():
    request = AsyncMock(side_effect=AssertionError("HTTP request issued"))
    with (
        patch.object(aiohttp.ClientSession, "_request", request),
        patch("media.audio.pipeline.get_whisper_pipeline", return_value=None),
        patch(
            "knowledge.connectors.audio_connector._transcribe_with_whisper_cpu",
            return_value="cpu text",
        ) as cpu,
    ):
        connector = _connector()
        assert await connector._run_transcription("/tmp/a.wav") == "cpu text"
    cpu.assert_called_once_with(audio_path="/tmp/a.wav", model_name=connector._whisper_model, language="en")
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_contrast_the_http_probe_does_record_a_whisper_transcribe_request():
    """Instrument check: the probe above would see a ``/whisper/transcribe`` call."""
    request = AsyncMock(return_value=MagicMock())
    async with aiohttp.ClientSession() as session:
        with patch.object(aiohttp.ClientSession, "_request", request):
            await session.post("http://worker.invalid/whisper/transcribe", json={})
    assert _urls(request) == ["http://worker.invalid/whisper/transcribe"]


async def _ingest(path, text: str) -> str:
    with (
        patch("media.audio.pipeline.get_whisper_pipeline", return_value=MagicMock()),
        patch(
            "media.audio.pipeline.transcribe_path",
            return_value=WhisperTranscription(text=text, language="unknown", chunks=[]),
        ),
        patch("knowledge.connectors.audio_connector._transcribe_with_whisper_cpu", return_value="") as cpu,
    ):
        out = await _connector()._run_transcription(path)
    cpu.assert_called_once()  # a rejected pipeline transcript falls through to CPU, never to the store
    return out


@pytest.mark.asyncio
async def test_a_stock_phrase_on_silent_audio_is_rejected_before_ingestion(tmp_path):
    """#20604: the text-only pipeline result carries no no_speech_prob, so energy is measured from the file."""
    assert await _ingest(_wav(tmp_path / "s.wav", 0.0), "Thank you for watching.") == ""


@pytest.mark.asyncio
async def test_real_speech_text_on_audible_audio_passes(tmp_path):
    with (
        patch("media.audio.pipeline.get_whisper_pipeline", return_value=MagicMock()),
        patch("media.audio.pipeline.transcribe_path", return_value=_pipeline_result()),
    ):
        assert await _connector()._run_transcription(_wav(tmp_path / "v.wav", 0.5)) == _TEXT


@pytest.mark.asyncio
async def test_connector_forwards_the_path_language_and_timeout_to_the_pipeline():
    transcribe = AsyncMock(return_value=_TEXT)
    connector = _connector()
    with patch("media.audio.pipeline.transcribe_file", transcribe):
        assert await connector._run_transcription("/tmp/a.wav") == _TEXT
    transcribe.assert_awaited_once_with("/tmp/a.wav", language="en", timeout=connector._npu_timeout)


@pytest.mark.asyncio
async def test_the_energy_measurement_runs_off_the_loop_thread(tmp_path):
    """#20604: the RMS pass runs off the loop thread; no timing pressure, so the thread always runs."""
    path = _wav(tmp_path / "long.wav", 0.5)
    seen: dict[str, int] = {}

    def _rms(*_a, **_k):
        seen["t"] = threading.get_ident()
        return 0.0

    with (
        patch("knowledge.connectors.audio_connector.decode_audio_bytes_async", AsyncMock(return_value=[0.0])),
        patch("knowledge.connectors.audio_connector.peak_window_rms", _rms),
    ):
        assert await _source_peak_rms(path, 30.0) == 0.0
    assert seen["t"] != threading.get_ident()


@pytest.mark.asyncio
async def test_a_slow_energy_measurement_times_out_to_none(tmp_path):
    """#20604: a measurement exceeding the connector timeout yields None so the phrase gates remain."""
    path = _wav(tmp_path / "long.wav", 0.5)
    release = threading.Event()
    timeouts: list[float] = []
    real_wait_for = asyncio.wait_for

    def _slow(*_a, **_k):
        release.wait(1)
        return 0.0

    async def _spy(awaitable, timeout=None):
        timeouts.append(timeout)
        return await real_wait_for(awaitable, timeout)

    with (
        patch("knowledge.connectors.audio_connector.decode_audio_bytes_async", AsyncMock(return_value=[0.0])),
        patch("knowledge.connectors.audio_connector.peak_window_rms", _slow),
        # The connector uses the asyncio module attribute: this patch is global for the test body and restored on exit.
        patch.object(asyncio, "wait_for", _spy),
    ):
        try:
            assert await _source_peak_rms(path, 0.05) is None
        finally:
            release.set()
    assert timeouts == [0.05]
