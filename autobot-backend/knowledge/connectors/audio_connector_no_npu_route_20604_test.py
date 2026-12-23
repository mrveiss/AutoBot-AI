# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Audio ingest transcribes on this node with the one pinned pipeline, behind an acoustic check (#20604, #23678).

``NPUClient.transcribe_audio`` used to POST to ``/whisper/transcribe``, a route no NPU worker serves, and the
connector kept a second Whisper engine from an undeclared package. The HTTP boundary is observed at
``aiohttp.ClientSession._request``, the single point every aiohttp call passes. ffmpeg is replaced by a copy,
so these tests decode real WAV files without the binary.
"""

import shutil
import wave
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import numpy as np
import pytest

from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_SIZE
from knowledge.connectors.audio_connector import AudioConnector, TranscriptionUnavailableError
from knowledge.connectors.models import ConnectorConfig
from media.audio.chunked_transcription import PieceTranscript
from media.audio.pipeline import WhisperTranscription
from media.audio.recording_energy import UnmeasurableAudioError
from services.npu_client import NPUClient

_TEXT = "the quarterly report is ready for review"
_PHANTOM = "Thank you for watching."


class _CopyingFfmpeg:
    """``extract_audio`` for inputs that already are 16 kHz mono WAV."""

    async def extract_audio(self, input_path, output_path, **_kwargs):
        shutil.copyfile(input_path, output_path)
        return output_path


@pytest.fixture(autouse=True)
def _ffmpeg():
    with patch("media.audio.recording_energy.get_ffmpeg_service", return_value=_CopyingFfmpeg()):
        yield


def _connector(language: str | None = "en", **extra) -> AudioConnector:
    config: dict = {"sources": [], **extra}
    if language is not None:
        config["language"] = language
    cfg = ConnectorConfig(connector_id="c-20604", connector_type="audio", name="audio", config=config)
    return AudioConnector(cfg)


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


def _pipeline_says(text: str):
    return patch(
        "media.audio.pipeline.transcribe_path",
        return_value=WhisperTranscription(text=text, language="unknown", chunks=[]),
    )


def _pipeline_loaded():
    return patch("media.audio.pipeline.get_whisper_pipeline", return_value=MagicMock())


@pytest.mark.asyncio
async def test_connector_transcribes_through_the_pipeline_with_no_http_request(tmp_path):
    request = AsyncMock(side_effect=AssertionError("HTTP request issued"))
    with patch.object(aiohttp.ClientSession, "_request", request), _pipeline_loaded(), _pipeline_says(_TEXT):
        assert (await _connector()._run_transcription(_wav(tmp_path / "v.wav", 0.5))).text == _TEXT
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_client_method_transcribes_through_the_pipeline_with_no_http_request():
    request = AsyncMock(side_effect=AssertionError("HTTP request issued"))
    with patch.object(aiohttp.ClientSession, "_request", request), _pipeline_loaded(), _pipeline_says(_TEXT):
        assert await NPUClient().transcribe_audio("/tmp/a.wav") == _TEXT
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_contrast_the_http_probe_does_record_a_whisper_transcribe_request():
    """Instrument check: the probe above would see a ``/whisper/transcribe`` call."""
    request = AsyncMock(return_value=MagicMock())
    async with aiohttp.ClientSession() as session:
        with patch.object(aiohttp.ClientSession, "_request", request):
            await session.post("http://worker.invalid/whisper/transcribe", json={})
    assert [str(call.args[1]) for call in request.await_args_list] == ["http://worker.invalid/whisper/transcribe"]


@pytest.mark.asyncio
async def test_an_unavailable_pipeline_fails_the_ingest(tmp_path):
    with patch("media.audio.pipeline.get_whisper_pipeline", return_value=None):
        with pytest.raises(TranscriptionUnavailableError):
            await _connector()._run_transcription(_wav(tmp_path / "v.wav", 0.5))


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", None])
async def test_a_stock_phrase_on_silent_audio_is_rejected_before_ingestion(tmp_path, language):
    with _pipeline_loaded(), _pipeline_says(_PHANTOM):
        assert (await _connector(language)._run_transcription(_wav(tmp_path / "s.wav", 0.0))).text == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", None])
async def test_real_speech_text_on_audible_audio_passes(tmp_path, language):
    with _pipeline_loaded(), _pipeline_says(_TEXT):
        assert (await _connector(language)._run_transcription(_wav(tmp_path / "v.wav", 0.5))).text == _TEXT


@pytest.mark.asyncio
async def test_audio_that_cannot_be_measured_fails_and_is_never_transcribed(tmp_path):
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"not audio")  # noqa: async_blocking_io
    with _pipeline_says(_PHANTOM) as transcribe:
        with pytest.raises(UnmeasurableAudioError):
            await _connector()._run_transcription(str(broken))
    transcribe.assert_not_called()


@pytest.mark.asyncio
async def test_a_recording_over_the_length_limit_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_MAX_SECONDS", "1")
    with pytest.raises(UnmeasurableAudioError):
        await _connector()._run_transcription(_wav(tmp_path / "long.wav", 0.5, seconds=2.0))


@pytest.mark.asyncio
@pytest.mark.parametrize(("configured", "expected"), [(120.0, 120.0), (1.0, 30.0)])
async def test_each_piece_gets_at_least_its_own_duration(tmp_path, configured, expected):
    transcribe = AsyncMock(return_value=PieceTranscript(_TEXT))
    connector = _connector(npu_timeout=configured)
    with patch("media.audio.chunked_transcription.transcribe_in_pieces", transcribe):
        await connector._run_transcription(_wav(tmp_path / "v.wav", 0.5))
    assert transcribe.await_args.kwargs["piece_timeout"] == expected


@pytest.mark.asyncio
async def test_a_requested_size_other_than_the_pinned_one_still_uses_the_pipeline(tmp_path, caplog):
    with _pipeline_loaded(), _pipeline_says(_TEXT):
        connector = _connector(whisper_model="small")
        assert (await connector._run_transcription(_wav(tmp_path / "v.wav", 0.5))).text == _TEXT
    assert "pinned" in caplog.text


@pytest.mark.parametrize("configured", [None, "", "   "])
def test_an_unset_or_blank_whisper_model_defaults_to_the_pinned_size(configured):
    """The default follows the SSOT model id, not a second literal copy of its size (#18477)."""
    extra = {} if configured is None else {"whisper_model": configured}
    assert _connector(**extra)._whisper_model == SPEECH_TO_TEXT_SIZE


@pytest.mark.parametrize("configured", ["/tmp/evil.pt", "../models/x", "base; rm", "gpt-4"])
def test_a_whisper_model_outside_the_known_sizes_is_refused(configured):
    with pytest.raises(ValueError, match="Unknown whisper_model"):
        _connector(whisper_model=configured)
