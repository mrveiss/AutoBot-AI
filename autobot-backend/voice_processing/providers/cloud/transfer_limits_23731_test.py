# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A recording sent to a cloud service is stopped for a stall, not for its length, and is not sent twice (#23731)."""

import asyncio
import wave
from unittest.mock import AsyncMock

import pytest

from voice_processing.providers import (
    ExternalSession,
    ProviderMayHaveTaken,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
)
from voice_processing.providers.cloud.base import _UPLOAD_TIMEOUT, answer_seconds, recording_stream


def _silence(path, seconds: int) -> str:
    """BLOCKING."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(bytes(16000 * seconds))
    return str(path)


@pytest.fixture
def limits(monkeypatch):
    monkeypatch.setenv("AUTOBOT_STT_CLOUD_STALL_SECONDS", "1")
    monkeypatch.setenv("AUTOBOT_STT_CLOUD_WAIT_SECONDS", "1")
    monkeypatch.setenv("AUTOBOT_STT_CLOUD_WAIT_PER_AUDIO_SECOND", "0.5")


@pytest.mark.asyncio
async def test_the_wait_for_an_answer_grows_with_the_recording(tmp_path, limits):
    short = await asyncio.to_thread(_silence, tmp_path / "short.wav", 1)
    long = await asyncio.to_thread(_silence, tmp_path / "long.wav", 60)
    assert (await answer_seconds(short), await answer_seconds(long)) == (1, 30)
    assert _UPLOAD_TIMEOUT.total is None


@pytest.mark.asyncio
async def test_sending_that_keeps_moving_outlives_the_stall_limit(tmp_path, limits):
    wav = await asyncio.to_thread(_silence, tmp_path / "a.wav", 60)
    async with recording_stream(wav) as audio:
        for _ in range(5):  # 2 s in all, never 1 s without progress
            await asyncio.to_thread(audio.read, 65536)
            await asyncio.sleep(0.4)


@pytest.mark.asyncio
async def test_sending_that_stalls_is_stopped(tmp_path, limits):
    wav = await asyncio.to_thread(_silence, tmp_path / "a.wav", 60)
    with pytest.raises(TimeoutError):
        async with recording_stream(wav) as audio:
            await asyncio.to_thread(audio.read, 65536)
            await asyncio.sleep(3)


class _External:
    provider_name, is_external, diarizes = "cloud", True, True

    def __init__(self, failure: Exception):
        self.transcribe = AsyncMock(side_effect=failure)

    def is_available(self):
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "sent"), [(ProviderMayHaveTaken("timed out"), 1), (RuntimeError("no"), 2)])
async def test_after_a_timeout_on_the_whole_file_nothing_more_is_sent(tmp_path, failure, sent):
    wav = await asyncio.to_thread(_silence, tmp_path / "a.wav", 1)
    cloud = _External(failure)
    registry = SpeechProviderRegistry()
    registry.register("en", cloud)
    registry.declare_opt_in(cloud, lambda: True)
    registry.declare_choice(lambda: "cloud")
    session = ExternalSession()
    for _ in range(2):  # the whole file, then a turn of it
        with pytest.raises(TranscriptionUnavailableError):
            await registry.transcribe_with_fallback(wav, "en", session)
        session.by_turn = True
    assert cloud.transcribe.await_count == sent
