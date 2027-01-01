# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The load of a speech model is given up on only when it stops moving (#23783)."""

import asyncio
import itertools
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from autobot_shared.single_flight import SingleFlight
from media.audio import model_load, pipeline, recorded_model
from transcriber.orchestrator import _failure_reason


@pytest.fixture
def release(monkeypatch):
    """A stand-in load that ends when the test says so, with fresh module state."""
    done = threading.Event()
    calls = []

    def load():
        calls.append(1)
        with model_load.loading("org/model"):
            done.wait(30)
        return "model"

    monkeypatch.setattr(pipeline, "get_whisper_pipeline", load)
    monkeypatch.setattr(model_load, "_loads", {})
    monkeypatch.setattr(model_load, "_shared_needed", {})
    monkeypatch.setattr(model_load, "_flight", SingleFlight())
    monkeypatch.setattr(model_load, "_POLL_SECONDS", 0.02)
    monkeypatch.setenv("AUTOBOT_WHISPER_LOAD_STALL_SECONDS", "0.2")
    done.calls, done.load = calls, load
    yield done
    done.set()


@pytest.mark.asyncio
async def test_a_load_that_makes_no_progress_ends_with_a_reason_and_is_left_behind(release, monkeypatch):
    monkeypatch.setattr(model_load, "_cached_bytes", lambda repos: 10)
    with pytest.raises(pipeline.SpeechModelStalledError) as stalled:
        await asyncio.wait_for(model_load.load_speech_model(), 10)
    assert model_load.load_left_behind() and pipeline.whisper_engine_hung()  # what replaces a worker
    assert _failure_reason(stalled.value) == str(stalled.value)
    with pytest.raises(pipeline.SpeechModelStalledError):  # a later caller joins the same stalled load
        await asyncio.wait_for(model_load.load_speech_model(), 10)
    assert len(release.calls) == 1


@pytest.mark.asyncio
async def test_the_transcriber_path_has_the_same_limit(release, monkeypatch):
    """Every transcriber use of the engine goes through ``run_inference``; knowledge ingest through the loader."""
    monkeypatch.setattr(model_load, "_cached_bytes", lambda repos: 10)
    monkeypatch.setattr(pipeline, "_POLL_SECONDS", 0.02)
    with pytest.raises(pipeline.SpeechModelStalledError):
        await asyncio.wait_for(pipeline.run_inference(release.load), 10)


@pytest.mark.asyncio
async def test_a_slow_load_that_keeps_moving_is_not_stopped(release, monkeypatch):
    seen = itertools.count()

    def growing(repos):
        size = next(seen)
        if size == 25:  # 25 polls of 0.02 s is well past the 0.2 s stall limit
            release.set()
        return size

    monkeypatch.setattr(model_load, "_cached_bytes", growing)
    assert await asyncio.wait_for(model_load.load_speech_model(), 10) == "model"
    assert not model_load.load_left_behind()


@pytest.mark.asyncio
async def test_a_caller_that_stops_waiting_leaves_the_load_to_the_others(release, monkeypatch):
    seen = itertools.count()
    monkeypatch.setattr(model_load, "_cached_bytes", lambda repos: next(seen))
    first = asyncio.create_task(model_load.load_speech_model())
    second = asyncio.create_task(model_load.load_speech_model())
    await asyncio.sleep(0)
    first.cancel()
    release.set()
    assert await asyncio.wait_for(second, 10) == "model"
    assert len(release.calls) == 1


def test_the_bytes_of_unfinished_downloads_count(tmp_path, monkeypatch):
    (tmp_path / "blobs").mkdir()
    (tmp_path / "blobs" / "a.incomplete").write_bytes(b"123")
    monkeypatch.setattr(model_load, "_model_cache_dirs", lambda repo: [str(tmp_path), str(tmp_path / "absent")])
    assert model_load._cached_bytes("org/model")[0] == 3


@pytest.mark.asyncio
async def test_a_stalled_load_of_one_model_does_not_stop_calls_that_need_another(release, monkeypatch):
    monkeypatch.setattr(model_load, "_cached_bytes", lambda repo: 10)
    monkeypatch.setattr(pipeline, "_POLL_SECONDS", 0.02)
    with pytest.raises(pipeline.SpeechModelStalledError):
        await asyncio.wait_for(model_load.load_speech_model(), 10)

    def loaded_model_call():
        with pipeline._inference(1.0):
            return "heard"

    assert await asyncio.wait_for(pipeline.run_inference(loaded_model_call), 10) == "heard"


@pytest.mark.asyncio
async def test_another_load_ending_does_not_clear_a_stalled_one(release, monkeypatch):
    monkeypatch.setattr(model_load, "_cached_bytes", lambda repo: 10)
    with pytest.raises(pipeline.SpeechModelStalledError):
        await asyncio.wait_for(model_load.load_speech_model(), 10)

    with model_load.loading("org/other"):
        pass

    assert model_load.load_left_behind() and model_load.stalled({"org/model"})
    assert not model_load.stalled({"org/other"})


@pytest.mark.asyncio
async def test_the_stall_check_runs_while_the_default_executor_is_full(monkeypatch):
    loop, release = asyncio.get_running_loop(), threading.Event()
    pool = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(pool)
    busy = loop.run_in_executor(None, release.wait, 30)
    monkeypatch.setattr(model_load, "_cached_bytes", lambda repo_id: (1, 1))
    try:
        with model_load.loading("some/model"):
            await asyncio.wait_for(model_load.check_load_progress(), 5)
    finally:
        release.set()
        await busy


def test_a_waiter_on_a_load_that_was_given_up_on_is_let_go(monkeypatch):
    """Otherwise every later caller leaves one more thread behind (#20096)."""
    monkeypatch.setattr(model_load, "_loads", {})
    monkeypatch.setattr(model_load, "_POLL_SECONDS", 0.02)
    lock, entered, outcome = threading.Lock(), threading.Event(), []

    def wait():
        try:
            with model_load.only_loader(lock, "org/model"):
                outcome.append("loaded")
        except pipeline.SpeechModelStalledError:
            outcome.append("given up")

    with lock, model_load.loading("org/model"):
        waiter = threading.Thread(target=lambda: (entered.set(), wait()), daemon=True)
        waiter.start()
        assert entered.wait(5)
        waiter.join(0.2)
        assert waiter.is_alive() and not outcome  # a load that is only slow is waited for
        model_load._loads["org/model"].left_behind = True
        waiter.join(5)
        assert outcome == ["given up"]

    wait()  # once the lock is free the next caller loads
    assert outcome == ["given up", "loaded"] and not lock.locked()


@pytest.mark.parametrize("model_id", ["openai/whisper-base", "openai/whisper-large-v3-turbo"])
def test_both_loaders_let_a_waiter_go(monkeypatch, model_id):
    lock = threading.Lock()
    stuck = model_load._Load()
    stuck.left_behind = True
    monkeypatch.setattr(model_load, "_loads", {model_id: stuck})
    monkeypatch.setattr(model_load, "_POLL_SECONDS", 0.02)
    monkeypatch.setattr(pipeline, "_TRANSFORMERS_AVAILABLE", True)
    monkeypatch.setattr(pipeline, "_whisper_pipeline", None)
    monkeypatch.setattr(pipeline, "_whisper_pipeline_lock", lock)
    monkeypatch.setattr(pipeline, "may_load", lambda *_model: True)
    monkeypatch.setattr(recorded_model, "_loaded", {})
    monkeypatch.setattr(recorded_model, "_integrity_errors", {})
    monkeypatch.setattr(recorded_model, "_locks", {model_id: lock})

    with lock, pytest.raises(pipeline.SpeechModelStalledError):
        if model_id == pipeline.WHISPER_MODEL:
            pipeline.get_whisper_pipeline()
        else:
            recorded_model.load_recorded(model_id, 1)


@pytest.mark.asyncio
async def test_speech_work_takes_no_thread_of_the_default_executor(monkeypatch):
    loop, release = asyncio.get_running_loop(), threading.Event()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    busy = loop.run_in_executor(None, release.wait, 30)
    try:
        assert await asyncio.wait_for(pipeline.run_inference(lambda: "heard"), 5) == "heard"
    finally:
        release.set()
        await busy
