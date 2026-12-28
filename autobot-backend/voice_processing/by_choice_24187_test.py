# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: the paths with their own local model follow the choice too, and never run it instead of a provider."""

import contextlib
from unittest.mock import AsyncMock

import numpy as np
import pytest

from api import voice
from knowledge.connectors import audio_connector
from media.audio import chunked_transcription, pipeline
from voice_processing import by_choice
from voice_processing import providers as speech
from voice_processing.providers import selection


@pytest.fixture
def chosen(monkeypatch):
    """Set the choice; decoding copies nothing and the registry is a recording stand-in."""
    registry = AsyncMock()
    registry.transcribe_with_fallback.return_value = speech.ProviderTranscription(
        None, [speech.TranscriptSegment("said", 0.0, 1.0, 0.9)]
    )
    monkeypatch.setattr(speech, "get_speech_provider_registry", lambda: registry)
    monkeypatch.setattr("media.audio.ffmpeg_service.FFmpegService.extract_audio", AsyncMock())

    @contextlib.asynccontextmanager
    async def decoded(data, target_rate=16_000):
        yield np.zeros(160, dtype=np.float32)

    monkeypatch.setattr("media.audio.decode.decoded_audio", decoded)

    def choose(value):
        monkeypatch.setattr(selection, "recognition_choice", lambda: value)
        return registry

    return choose


@pytest.mark.asyncio
async def test_this_server_chosen_leaves_the_caller_to_its_own_model(chosen):
    registry = chosen(selection.LOCAL)

    assert await by_choice.clip_result(b"audio", "en") is None
    registry.transcribe_with_fallback.assert_not_awaited()


@pytest.mark.asyncio
async def test_not_configured_is_answered_as_that(chosen):
    chosen(None)

    with pytest.raises(by_choice.RecognitionRefused) as refused:
        await by_choice.clip_result(b"audio", "en")

    assert (refused.value.status_code, refused.value.detail) == (503, by_choice.NOT_CONFIGURED_DETAIL)


@pytest.mark.asyncio
async def test_a_chosen_provider_gets_the_clip_under_the_short_language_code(chosen):
    registry = chosen("deepgram")

    result = await by_choice.clip_result(b"audio", "lv-LV")

    assert result["text"] == "said"
    assert registry.transcribe_with_fallback.await_args.args[1] == "lv"


@pytest.mark.asyncio
async def test_a_failed_provider_is_an_error_and_no_local_model_runs(chosen, monkeypatch):
    registry = chosen("deepgram")
    registry.transcribe_with_fallback.side_effect = speech.TranscriptionUnavailableError(
        "en", ["down"], code=speech.PROVIDER_FAILED
    )
    local = AsyncMock()
    monkeypatch.setattr(voice, "_transcribe_with_whisper", local)

    with pytest.raises(by_choice.RecognitionRefused) as refused:
        await by_choice.clip_result(b"audio", "en")

    assert refused.value.status_code == 502
    local.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_clip_nobody_could_name_is_sent_as_that_and_not_refused(chosen, monkeypatch):
    registry = chosen("deepgram")
    monkeypatch.setattr(by_choice, "_heard_language", AsyncMock(return_value=""))

    await by_choice.samples_text(np.zeros(160, dtype=np.float32), 16_000)

    assert registry.transcribe_with_fallback.await_args.args[1] == speech.AUTO_LANGUAGE


@pytest.mark.asyncio
async def test_knowledge_base_audio_goes_to_the_chosen_provider(chosen, monkeypatch):
    chosen("deepgram")
    in_pieces = AsyncMock()
    monkeypatch.setattr(chunked_transcription, "transcribe_in_pieces", in_pieces)

    transcript = await audio_connector._transcribe_with_pipeline("talk.mp3", "en", 60.0)

    assert transcript.text == "said"
    in_pieces.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_file_entry_of_the_pipeline_follows_the_choice(chosen, monkeypatch):
    chosen("deepgram")
    loaded = AsyncMock()
    monkeypatch.setattr(pipeline, "_transcribe_file_blocking", loaded)

    assert await pipeline.transcribe_file("talk.wav", language="en") == "said"
    loaded.assert_not_called()
