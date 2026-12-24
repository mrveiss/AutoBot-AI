# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An inference is hung only past its own budget, which grows with the audio; a busy engine is waited for (#23121)."""

import asyncio
import threading
from unittest.mock import AsyncMock

import pytest

from media.audio import pipeline


class _Held:
    """A model call that stays inside the engine until released."""

    def __init__(self):
        self.inside, self.release = threading.Event(), threading.Event()

    def __call__(self, *_args, **_kwargs):
        self.inside.set()
        self.release.wait(30)
        return {"text": "late"}


@pytest.fixture()
def engine(monkeypatch):
    monkeypatch.setattr(pipeline, "_whisper_inference_lock", threading.Lock())
    monkeypatch.setattr(pipeline, "_holder_deadline", None)
    monkeypatch.setattr(pipeline, "_POLL_SECONDS", 0.02)
    return pipeline


def _call(engine, model, path="a.m4a"):
    return engine._call_pipe(model, path, timestamps=True, generate_kwargs={})


def _budget(monkeypatch, seconds: float) -> None:
    monkeypatch.setenv("AUTOBOT_WHISPER_BUDGET_UNKNOWN_SECONDS", str(seconds))


def test_the_budget_grows_with_the_audio_and_unknown_lengths_get_their_own(monkeypatch):
    monkeypatch.setenv("AUTOBOT_WHISPER_BUDGET_BASE_SECONDS", "100")
    monkeypatch.setenv("AUTOBOT_WHISPER_BUDGET_PER_AUDIO_SECOND", "3")
    monkeypatch.setenv("AUTOBOT_WHISPER_BUDGET_UNKNOWN_SECONDS", "999")

    assert pipeline.inference_budget_seconds(60.0) == 280.0
    assert pipeline.inference_budget_seconds(None) == 999.0


@pytest.mark.asyncio
async def test_a_call_past_its_budget_is_given_up_refuses_others_and_frees_the_engine_when_it_returns(
    engine, monkeypatch
):
    _budget(monkeypatch, 0.05)
    model = _Held()
    with pytest.raises(engine.TranscriptionEngineHung):
        await engine.run_inference(_call, engine, model)
    with pytest.raises(engine.TranscriptionEngineHung):
        await asyncio.to_thread(_call, engine, lambda *_a, **_k: {"text": "never"})

    model.release.set()
    assert await asyncio.to_thread(engine._whisper_inference_lock.acquire, timeout=30)
    engine._whisper_inference_lock.release()
    assert not engine.whisper_engine_hung()
    assert (await engine.run_inference(_call, engine, lambda *_a, **_k: {"text": "again"})).text == "again"


@pytest.mark.asyncio
async def test_a_caller_waits_for_a_long_recording_that_is_within_its_budget(engine, monkeypatch):
    """However many waits pass, a busy engine is never taken for a hung one."""
    _budget(monkeypatch, 3600)
    model = _Held()
    holder = asyncio.ensure_future(engine.run_inference(_call, engine, model))
    assert await asyncio.to_thread(model.inside.wait, 30)
    waiter = asyncio.ensure_future(engine.run_inference(_call, engine, lambda *_a, **_k: {"text": "next"}))

    refused, _ = await asyncio.wait({waiter}, timeout=10 * engine._POLL_SECONDS)
    assert not refused and not engine.whisper_engine_hung()

    model.release.set()
    assert (await holder).text == "late" and (await waiter).text == "next"


@pytest.mark.asyncio
async def test_a_slow_model_load_never_counts_as_a_hung_engine(engine, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(engine, "get_whisper_pipeline", lambda: release.wait(30) and None)
    call = asyncio.ensure_future(engine.transcribe_file("a.wav", timeout=0.01))

    refused, _ = await asyncio.wait({call}, timeout=10 * engine._POLL_SECONDS)
    assert not refused and not engine.whisper_engine_hung()

    release.set()
    with pytest.raises(asyncio.TimeoutError):
        await call


@pytest.mark.asyncio
async def test_a_timeout_is_raised_only_after_the_inference_thread_has_ended(engine, monkeypatch):
    """So the caller's fallback never runs beside the inference it replaces."""
    release, ended = threading.Event(), threading.Event()

    def slow(_path, _language):
        release.wait(30)
        ended.set()

    monkeypatch.setattr(engine, "_transcribe_file_blocking", slow)
    asyncio.get_running_loop().call_later(0.2, release.set)
    with pytest.raises(asyncio.TimeoutError):
        await engine.transcribe_file("a.wav", timeout=0.01)
    assert ended.is_set()


def test_a_budget_that_cannot_be_read_does_not_keep_the_engine(engine, monkeypatch):
    def unreadable(_seconds):
        raise ValueError("bad setting")

    monkeypatch.setattr(engine, "inference_budget_seconds", unreadable)
    with pytest.raises(ValueError):
        _call(engine, _Held())
    assert not engine._whisper_inference_lock.locked()


@pytest.mark.asyncio
async def test_live_voice_input_answers_503_while_the_engine_is_hung(engine, monkeypatch):
    from api.voice import TranscriptionFailed, _transcribe_with_whisper

    monkeypatch.setattr(engine, "run_inference", AsyncMock(side_effect=engine.TranscriptionEngineHung()))
    with pytest.raises(TranscriptionFailed) as refused:
        await _transcribe_with_whisper(b"RIFF", "audio/wav")
    assert refused.value.status_code == 503


def test_a_hung_engine_is_not_reported_as_a_failed_transcription(engine):
    from api.voice import _whisper_sync

    with engine._whisper_inference_lock:
        engine._holder_deadline = 0.0
        with pytest.raises(engine.TranscriptionEngineHung):
            _whisper_sync(lambda *_a, **_k: {"text": "never"}, b"RIFF", "audio/wav")


@pytest.mark.asyncio
async def test_a_knowledge_upload_reports_a_hung_engine_as_no_speech_model(engine, monkeypatch):
    from knowledge.connectors import audio_connector
    from media.audio import chunked_transcription, recording_energy

    monkeypatch.setattr(recording_energy, "decode_and_measure", AsyncMock(return_value=("a.wav", None)))
    hung = AsyncMock(side_effect=engine.TranscriptionEngineHung())
    monkeypatch.setattr(chunked_transcription, "transcribe_in_pieces", hung)
    with pytest.raises(audio_connector.SpeechModelUnavailableError):
        await audio_connector._transcribe_with_pipeline("a.mp3", None, 1.0)
