# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Recorded files may use a larger pinned model; a small host falls back and says so (#23664)."""

import asyncio
import threading
from unittest.mock import MagicMock

import pytest

from autobot_shared.pinned_model_registry import get_pinned_revision, pinned_weight_files
from autobot_shared.ssot_hf_models import RECORDED_SPEECH_MODELS, SPEECH_TO_TEXT_MODEL
from media.audio import pipeline, recorded_model


def test_every_selectable_model_has_a_revision_and_weight_digests():
    for model_id in RECORDED_SPEECH_MODELS:
        assert get_pinned_revision(model_id)
        assert pinned_weight_files(model_id)


def test_the_default_is_the_live_speech_model(monkeypatch):
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", raising=False)
    assert recorded_model.select_model().model_id == SPEECH_TO_TEXT_MODEL


def test_a_configured_larger_model_is_chosen_when_memory_allows(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", "openai/whisper-small")
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 100_000)
    choice = recorded_model.select_model()
    assert (choice.model_id, choice.note) == ("openai/whisper-small", None)


def test_a_small_host_uses_the_smaller_model_and_says_why(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", "openai/whisper-large-v3-turbo")
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 100)
    loader = MagicMock()
    pipe, choice = recorded_model.recorded_pipeline(loader)
    assert pipe is loader.return_value
    assert (choice.model_id, choice.note) == (SPEECH_TO_TEXT_MODEL, "insufficient_memory")


# ── a timed-out inference never runs beside the caller's fallback (#23121) ──


@pytest.mark.asyncio
async def test_a_timeout_is_raised_only_after_the_inference_thread_has_ended(monkeypatch):
    release, ended = threading.Event(), threading.Event()

    def slow(path, language):
        release.wait(5)
        ended.set()
        return "late"

    monkeypatch.setattr(pipeline, "_transcribe_file_blocking", slow)
    call = asyncio.ensure_future(pipeline.transcribe_file("a.wav", timeout=0.05))
    await asyncio.sleep(0.3)
    assert not call.done(), "the caller would start its fallback while the thread still runs"

    release.set()
    with pytest.raises(asyncio.TimeoutError):
        await call
    assert ended.is_set()


@pytest.mark.asyncio
async def test_an_inference_that_never_returns_marks_the_engine_and_later_callers_fail_fast(monkeypatch):
    from media.audio import pipeline

    release = threading.Event()
    monkeypatch.setenv("AUTOBOT_WHISPER_HUNG_GRACE_SECONDS", "0.05")
    monkeypatch.setattr(pipeline, "_engine_hung", threading.Event())
    monkeypatch.setattr(pipeline, "_transcribe_file_blocking", lambda *_: release.wait(5))
    with pytest.raises(pipeline.TranscriptionEngineHung):
        await pipeline.transcribe_file("a.wav", timeout=0.05)
    with pytest.raises(pipeline.TranscriptionEngineHung):
        await asyncio.to_thread(pipeline._call_pipe, None, "b.wav", timestamps=True, generate_kwargs=None)
    release.set()
