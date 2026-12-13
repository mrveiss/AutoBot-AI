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

from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from knowledge.connectors.audio_connector import AudioConnector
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
        assert await _connector()._run_transcription("/tmp/a.wav") == "cpu text"
    cpu.assert_called_once()
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_contrast_the_http_probe_does_record_a_whisper_transcribe_request():
    """Instrument check: the probe above would see a ``/whisper/transcribe`` call."""
    request = AsyncMock(return_value=MagicMock())
    async with aiohttp.ClientSession() as session:
        with patch.object(aiohttp.ClientSession, "_request", request):
            await session.post("http://worker.invalid/whisper/transcribe", json={})
    assert _urls(request) == ["http://worker.invalid/whisper/transcribe"]
