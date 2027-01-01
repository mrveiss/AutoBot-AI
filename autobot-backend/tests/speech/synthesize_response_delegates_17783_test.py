# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``VoiceProcessingSystem.synthesize_response`` speaks through the chosen provider and no other (#17783, #23066)."""

import array
import io
import sys
import wave
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from services.tts_client import TTSReferenceAudioRejected, TTSWorkerUnavailable, raise_for_worker_status
from services.tts_rate import TTSRateUnsupported
from voice_processing.system import VoiceProcessingSystem
from voice_processing.tts_engine import TextToSpeechEngine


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


def _system() -> VoiceProcessingSystem:
    """The system with its real speech engine."""
    system = VoiceProcessingSystem.__new__(VoiceProcessingSystem)
    system.tts_engine = TextToSpeechEngine()
    return system


@pytest.fixture(autouse=True)
def offline():
    """The offline engine, watched; the task tracker does not write."""
    tracker = MagicMock()
    tracker.track_task.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
    tracker.track_task.return_value.__aexit__ = AsyncMock(return_value=False)
    with (
        patch("voice_processing.tts_engine.get_task_tracker", return_value=tracker),
        patch("voice_processing.synthesis.offline.get_offline_speech_engine") as engine,
    ):
        yield engine


@pytest.mark.asyncio
async def test_the_worker_answers_and_the_offline_engine_is_not_touched(offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"WORKER")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"voice_id": "alba"}) == b"WORKER"
    client.synthesize.assert_awaited_once_with("hi", voice_id="alba")
    offline.assert_not_called()


@pytest.mark.asyncio
async def test_an_unreachable_worker_yields_no_audio_and_no_other_engine_answers(offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=TTSWorkerUnavailable("TTS worker error 503"))
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi") == b""
    offline.assert_not_called()


@pytest.mark.asyncio
async def test_while_speech_output_is_not_configured_nothing_speaks(monkeypatch, offline) -> None:
    monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", "")
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock()
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi") == b""
    client.synthesize.assert_not_called()
    offline.assert_not_called()


@pytest.mark.asyncio
async def test_the_default_rate_is_the_voice_s_own_speed_and_is_not_asked_for(offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=_tone([10000, -10000]))
    with patch("services.tts_client.get_tts_client", return_value=client):
        audio = await system.synthesize_response("hi", {"rate": 150, "volume": 0.0, "voice_id": "alba"})
    assert _peak(audio) == 0
    client.synthesize.assert_awaited_once_with("hi", voice_id="alba")
    offline.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("volume", "peak"), [(0.0, 0), (0.5, 5000), (1.0, 10000)])
async def test_volume_is_applied_to_the_worker_audio_and_the_worker_stays_first(
    volume: float, peak: int, offline
) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=_tone([10000, -10000, 2000]))
    with patch("services.tts_client.get_tts_client", return_value=client):
        audio = await system.synthesize_response("hi", {"volume": volume, "voice_id": "alba"})
    assert _peak(audio) == peak  # volume 0.0 is silent, never the worker's audible default
    client.synthesize.assert_awaited_once_with("hi", voice_id="alba")
    offline.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("volume", "peak"), [(-1.0, 0), (7.0, 10000), (float("nan"), 10000), ("loud", 10000), (10**400, 10000)]
)
async def test_an_out_of_range_or_unparsable_volume_is_clamped_or_ignored_never_inverted(volume, peak: int) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=_tone([10000, -10000]))
    with patch("services.tts_client.get_tts_client", return_value=client):
        audio = await system.synthesize_response("hi", {"volume": volume})
    assert _peak(audio) == peak


@pytest.mark.asyncio
async def test_audio_that_cannot_take_the_volume_is_not_played_louder_than_asked(offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"not a wav")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"volume": 0.5}) == b""
    offline.assert_not_called()


@pytest.mark.asyncio
async def test_contrast_settings_without_rate_or_volume_return_the_worker_audio_untouched(offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"WORKER")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"voice_id": "alba"}) == b"WORKER"
    offline.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [TTSReferenceAudioRejected("bad reference"), RuntimeError("TTS worker error 400: bad request"), ValueError("x")],
)
async def test_a_caller_error_propagates_and_the_offline_engine_is_not_called(error: Exception, offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=error)
    with patch("services.tts_client.get_tts_client", return_value=client):
        with pytest.raises(type(error)):
            await system.synthesize_response("hi")
    offline.assert_not_called()


def test_the_client_types_a_5xx_as_unavailable_and_a_4xx_as_a_plain_refusal() -> None:
    with pytest.raises(TTSWorkerUnavailable):
        raise_for_worker_status(503, "down")
    with pytest.raises(RuntimeError) as refused:
        raise_for_worker_status(400, "bad")
    assert not isinstance(refused.value, TTSWorkerUnavailable)


@pytest.mark.asyncio
async def test_the_chosen_offline_engine_applies_the_rate_and_its_own_volume(monkeypatch, offline) -> None:
    monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", "offline")
    offline.return_value.synthesize_wav = AsyncMock(return_value=_tone([10000, -10000]))
    system = _system()
    audio = await system.synthesize_response("hi", {"rate": 120})
    offline.return_value.synthesize_wav.assert_called_once_with("hi", 120)
    assert _peak(audio) == 8000  # the engine's default volume, 0.8


@pytest.mark.asyncio
@pytest.mark.parametrize(("wpm", "factor"), [(225, 1.5), ("75", 0.5), (10, 0.5), (900, 2.0)])
async def test_the_worker_is_asked_for_the_rate_as_a_factor_within_the_range(wpm, factor: float, offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"WORKER")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"rate": wpm}) == b"WORKER"
    client.synthesize.assert_awaited_once_with("hi", voice_id="", rate=factor)
    offline.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("wpm", ["fast", float("nan"), float("inf"), None])
async def test_an_unparsable_rate_is_ignored(wpm, offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"WORKER")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"rate": wpm}) == b"WORKER"
    client.synthesize.assert_awaited_once_with("hi", voice_id="")


@pytest.mark.asyncio
async def test_a_worker_too_old_for_the_rate_speaks_at_its_own_and_that_is_said(offline) -> None:
    system = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=[TTSRateUnsupported("update the speech worker"), b"WORKER"])
    with patch("services.tts_client.get_tts_client", return_value=client):
        with patch("voice_processing.tts_engine.logger") as log:
            assert await system.synthesize_response("hi", {"rate": 225}) == b"WORKER"
    assert client.synthesize.await_args_list == [call("hi", voice_id="", rate=1.5), call("hi", voice_id="")]
    log.warning.assert_called_once()
    offline.assert_not_called()
