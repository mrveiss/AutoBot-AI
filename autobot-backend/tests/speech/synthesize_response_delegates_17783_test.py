# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``VoiceProcessingSystem.synthesize_response`` goes through the canonical TTS client (#17783)."""

import array
import io
import sys
import wave
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.tts_client import TTSReferenceAudioRejected, TTSWorkerUnavailable, raise_for_worker_status
from voice_processing.system import VoiceProcessingSystem


def _tone(samples: list[int]) -> bytes:
    """A 16-bit mono WAV of *samples*, as the TTS worker writes (PCM_16)."""
    data = array.array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(24000)
        out.writeframes(data.tobytes())
    return buffer.getvalue()


def _peak(wav_bytes: bytes) -> int:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        data = array.array("h", wav.readframes(wav.getnframes()))
    if sys.byteorder == "big":
        data.byteswap()
    return max(abs(s) for s in data)


def _system() -> tuple[VoiceProcessingSystem, MagicMock]:
    system = VoiceProcessingSystem.__new__(VoiceProcessingSystem)
    system.tts_engine = MagicMock()
    system.tts_engine.synthesize_speech = AsyncMock(return_value=b"OFFLINE")
    return system, system.tts_engine


@pytest.mark.asyncio
async def test_the_worker_answers_and_the_offline_engine_is_not_touched() -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"WORKER")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"voice_id": "alba"}) == b"WORKER"
    client.synthesize.assert_awaited_once_with("hi", voice_id="alba")
    offline.synthesize_speech.assert_not_called()


@pytest.mark.asyncio
async def test_contrast_an_unreachable_worker_falls_back_to_the_offline_engine() -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=TTSWorkerUnavailable("TTS worker error 503"))
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi") == b"OFFLINE"
    request = offline.synthesize_speech.call_args.args[0]
    assert (request.text, request.output_format) == ("hi", "wav")


@pytest.mark.asyncio
async def test_a_rate_request_tries_the_offline_engine_first_which_honours_it() -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=AssertionError("worker cannot change speaking rate"))
    settings = {"volume": 0.0, "rate": 100}
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", settings) == b"OFFLINE"
    client.synthesize.assert_not_called()
    assert offline.synthesize_speech.call_args.args[0].voice_settings == settings


@pytest.mark.asyncio
@pytest.mark.parametrize(("volume", "peak"), [(0.0, 0), (0.5, 5000), (1.0, 10000)])
async def test_volume_is_applied_to_the_worker_audio_and_the_worker_stays_first(volume: float, peak: int) -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=_tone([10000, -10000, 2000]))
    with patch("services.tts_client.get_tts_client", return_value=client):
        audio = await system.synthesize_response("hi", {"volume": volume, "voice_id": "alba"})
    assert _peak(audio) == peak  # volume 0.0 is silent, never the worker's audible default
    client.synthesize.assert_awaited_once_with("hi", voice_id="alba")
    offline.synthesize_speech.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("volume", "peak"), [(-1.0, 0), (7.0, 10000), (float("nan"), 10000), ("loud", 10000), (10**400, 10000)]
)
async def test_an_out_of_range_or_unparsable_volume_is_clamped_or_ignored_never_inverted(volume, peak: int) -> None:
    system, _ = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=_tone([10000, -10000]))
    with patch("services.tts_client.get_tts_client", return_value=client):
        audio = await system.synthesize_response("hi", {"volume": volume})
    assert _peak(audio) == peak


@pytest.mark.asyncio
async def test_worker_audio_that_cannot_take_the_volume_falls_back_to_the_offline_engine() -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"not a wav")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"volume": 0.5}) == b"OFFLINE"
    assert offline.synthesize_speech.call_args.args[0].voice_settings == {"volume": 0.5}


@pytest.mark.asyncio
async def test_with_no_offline_audio_the_worker_still_speaks_a_rate_request_at_the_requested_volume() -> None:
    """#23136: an unavailable offline engine yields b"", and the healthy worker answers instead of silence."""
    system, offline = _system()
    offline.synthesize_speech = AsyncMock(return_value=b"")
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=_tone([10000, -10000]))
    with patch("services.tts_client.get_tts_client", return_value=client):
        audio = await system.synthesize_response("hi", {"rate": 150, "volume": 0.0, "voice_id": "alba"})
    assert _peak(audio) == 0
    client.synthesize.assert_awaited_once_with("hi", voice_id="alba")
    offline.synthesize_speech.assert_awaited_once()


@pytest.mark.asyncio
async def test_with_neither_engine_available_a_rate_request_yields_no_audio_and_offline_is_tried_once() -> None:
    system, offline = _system()
    offline.synthesize_speech = AsyncMock(return_value=b"")
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=TTSWorkerUnavailable("TTS worker error 503"))
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"rate": 150}) == b""
    offline.synthesize_speech.assert_awaited_once()


@pytest.mark.asyncio
async def test_contrast_settings_without_rate_or_volume_return_the_worker_audio_untouched() -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"WORKER")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"voice_id": "alba"}) == b"WORKER"
    offline.synthesize_speech.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [TTSReferenceAudioRejected("bad reference"), RuntimeError("TTS worker error 400: bad request"), ValueError("x")],
)
async def test_a_caller_error_propagates_and_the_offline_engine_is_not_called(error: Exception) -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=error)
    with patch("services.tts_client.get_tts_client", return_value=client):
        with pytest.raises(type(error)):
            await system.synthesize_response("hi")
    offline.synthesize_speech.assert_not_called()


def test_the_client_types_a_5xx_as_unavailable_and_a_4xx_as_a_plain_refusal() -> None:
    with pytest.raises(TTSWorkerUnavailable):
        raise_for_worker_status(503, "down")
    with pytest.raises(RuntimeError) as refused:
        raise_for_worker_status(400, "bad")
    assert not isinstance(refused.value, TTSWorkerUnavailable)
