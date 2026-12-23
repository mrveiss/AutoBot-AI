# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every inference has a budget that grows with the audio, and a slow holder is not hung for good (#23121)."""

import asyncio
import threading
import time

import pytest

from media.audio import pipeline


@pytest.fixture()
def engine(monkeypatch):
    monkeypatch.setattr(pipeline, "_engine_hung", threading.Event())
    monkeypatch.setattr(pipeline, "_whisper_inference_lock", threading.Lock())
    return pipeline


def test_the_budget_grows_with_the_audio_and_unknown_lengths_get_their_own(monkeypatch):
    monkeypatch.setenv("AUTOBOT_WHISPER_BUDGET_BASE_SECONDS", "100")
    monkeypatch.setenv("AUTOBOT_WHISPER_BUDGET_PER_AUDIO_SECOND", "3")
    monkeypatch.setenv("AUTOBOT_WHISPER_BUDGET_UNKNOWN_SECONDS", "999")

    assert pipeline.inference_budget_seconds(60.0) == 280.0
    assert pipeline.inference_budget_seconds(None) == 999.0


@pytest.mark.asyncio
async def test_an_inference_past_its_budget_raises_and_the_mark_clears_when_it_ends(engine, monkeypatch):
    monkeypatch.setenv("AUTOBOT_WHISPER_BUDGET_UNKNOWN_SECONDS", "0.05")
    release = threading.Event()

    def hung(*_args, **_kwargs):
        release.wait(30)
        return {"text": "late"}

    with pytest.raises(engine.TranscriptionEngineHung):
        await engine.run_inference(lambda: engine._call_pipe(hung, "a.m4a", timestamps=True, generate_kwargs=None))
    assert engine.whisper_engine_hung()

    release.set()
    for _ in range(100):
        if not engine.whisper_engine_hung():
            break
        await asyncio.sleep(0.05)
    assert not engine.whisper_engine_hung()


@pytest.mark.asyncio
async def test_a_waiter_that_gave_up_on_a_slow_holder_does_not_leave_the_engine_hung(engine, monkeypatch):
    monkeypatch.setenv("AUTOBOT_WHISPER_LOCK_WAIT_SECONDS", "0.05")

    def slow(*_args, **_kwargs):
        time.sleep(0.5)
        return {"text": "ok"}

    holder = asyncio.create_task(
        asyncio.to_thread(engine._call_pipe, slow, "a.m4a", timestamps=True, generate_kwargs={})
    )
    await asyncio.sleep(0.1)
    with pytest.raises(engine.TranscriptionEngineHung):
        await asyncio.to_thread(engine._call_pipe, slow, "b.m4a", timestamps=True, generate_kwargs={})
    await holder

    assert not engine.whisper_engine_hung()
