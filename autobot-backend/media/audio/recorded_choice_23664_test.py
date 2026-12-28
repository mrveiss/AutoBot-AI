# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Knowledge audio and long uploads use the recorded-file model; live speech does not (#23664)."""

from unittest.mock import MagicMock

import pytest

from media.audio import chunked_transcription, model_load, pipeline, recorded_model


@pytest.fixture
def models(monkeypatch):
    live, larger = MagicMock(name="live"), MagicMock(name="larger")
    wanted = next(iter(recorded_model.RECORDED_SPEECH_MODELS))
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", wanted)
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 10**9)
    monkeypatch.setattr(recorded_model, "_loaded", {wanted: larger})
    monkeypatch.setattr(recorded_model, "_retry_at", {})
    monkeypatch.setattr(pipeline, "get_whisper_pipeline", lambda: live)
    return live, larger


@pytest.mark.asyncio
async def test_a_recorded_file_is_transcribed_with_the_recorded_file_model(models):
    _live, larger = models
    assert await chunked_transcription._load_model() is larger


@pytest.mark.asyncio
async def test_live_speech_keeps_the_live_model(models):
    live, _larger = models
    assert await model_load.load_speech_model() is live
    assert recorded_model.select_model().model_id == recorded_model.WHISPER_MODEL
