# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""An unused speech model is released and loaded again on the next use (#20097). Fake models and clock."""

from __future__ import annotations

import contextlib
import gc
import threading
import weakref
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from autobot_shared import pinned_model_registry
from media.audio import chunked_transcription, model_idle, model_load, model_use, pipeline, recorded_model

_LIVE = pipeline.WHISPER_MODEL
_LARGE = "org/large"
_IDLE = 600
_LATVIAN = recorded_model.language_speech_model("lv").model_id


class _Pipe:
    device = "cpu"


class _Timer:
    started: list = []

    def __init__(self, delay, function):
        self.delay, self.function, self.daemon = delay, function, False

    def start(self):
        _Timer.started.append(self)


@pytest.fixture
def clock(monkeypatch):
    """Both caches empty, a clock the test moves, and a timer that never fires by itself."""
    now = [1000.0]
    _Timer.started = []
    monkeypatch.setattr(model_idle, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(model_idle, "threading", SimpleNamespace(Timer=_Timer, Lock=threading.Lock))
    state = {"IDLE_SECONDS": _IDLE, "_timer": None, "_lock": threading.Lock()}
    for name, value in {**state, "_used_at": {}, "_busy": {}, "_released": {}}.items():
        monkeypatch.setattr(model_idle, name, value)
    monkeypatch.setattr(model_idle, "logger", MagicMock())
    monkeypatch.setattr(model_idle, "return_free_heap", lambda: None)
    monkeypatch.setattr(model_idle.cpu_fallback, "release_cached_memory", lambda: None)
    for name in ("_loaded", "_live_loads", "_file_stamps"):
        monkeypatch.setattr(recorded_model, name, {})
    monkeypatch.setattr(recorded_model, "_file_stamp", lambda model_id: "stamp")
    monkeypatch.setattr(pipeline, "_whisper_pipeline", None)
    monkeypatch.setattr(model_use, "_model_of_pipe", {})
    monkeypatch.setattr(model_use, "stays_loaded", lambda model_id: None)
    monkeypatch.setattr(model_use, "no_longer_loaded", lambda model_id: None)
    return now


def _load(model_id: str) -> _Pipe:
    """Put a fake pipeline in its cache as a load does; the test holds the only other reference."""
    pipe = _Pipe()
    if model_id == _LIVE:
        pipeline._whisper_pipeline = pipe
    else:
        recorded_model._loaded[model_id] = pipe
        recorded_model._file_stamps[model_id] = "stamp"
    model_use.register_pipeline(pipe, model_id)
    model_idle.taken(model_id, lambda: pipe)
    return pipe


def _loaded() -> set:
    return set(recorded_model.loaded_devices())


@pytest.mark.parametrize("model_id", [_LIVE, _LARGE])
def test_a_model_unused_for_the_idle_time_is_released_and_its_memory_freed(clock, model_id):
    alive = weakref.ref(_load(model_id))
    clock[0] += _IDLE

    model_idle.release_idle()
    gc.collect()

    assert _loaded() == set()
    assert alive() is None


def test_a_use_starts_the_idle_time_again(clock):
    _load(_LARGE)
    clock[0] += _IDLE - 1
    model_idle.taken(_LARGE, lambda: recorded_model._loaded.get(_LARGE))
    clock[0] += _IDLE - 1

    model_idle.release_idle()

    assert _loaded() == {_LARGE}


def test_a_model_in_use_is_kept_however_long_the_use_takes(clock):
    pipe = _load(_LIVE)
    with model_idle.in_use(pipe):
        clock[0] += _IDLE * 3
        model_idle.release_idle()
        assert _loaded() == {_LIVE}
    clock[0] += _IDLE - 1
    model_idle.release_idle()
    assert _loaded() == {_LIVE}  # the time runs from the end of the use


def test_a_use_of_a_replacement_keeps_the_model_too(clock):
    """The processor fallback may swap the pipeline during a call (#20095)."""
    pipe = _load(_LARGE)
    with model_idle.in_use(pipe):
        recorded_model._swap(pipe, _Pipe())
        clock[0] += _IDLE * 2
        model_idle.release_idle()

    assert _loaded() == {_LARGE}


@pytest.mark.parametrize("model_id", [_LIVE, _LARGE])
def test_a_released_copy_a_caller_still_holds_is_taken_back_instead_of_a_second_one(clock, model_id):
    held = _load(model_id)
    clock[0] += _IDLE
    model_idle.release_idle()
    assert _loaded() == set()

    with model_idle.in_use(held):
        assert recorded_model._all_loaded() == {model_id: held}
    assert model_use.model_of(held) == model_id


def test_a_released_copy_is_not_taken_back_once_its_files_changed(clock, monkeypatch):
    held = _load(_LARGE)
    clock[0] += _IDLE
    model_idle.release_idle()
    monkeypatch.setattr(recorded_model, "_file_stamp", lambda model_id: "other")

    assert model_idle.taken(_LARGE, lambda: recorded_model._loaded.get(_LARGE)) is None
    assert held is not None and _loaded() == set()


def test_the_live_loader_result_does_not_keep_the_released_model(clock):
    load = Future()
    load.set_result((_load(_LARGE), None))
    recorded_model._live_loads[_LARGE] = load
    alive = weakref.ref(recorded_model._loaded[_LARGE])
    del load
    clock[0] += _IDLE

    model_idle.release_idle()
    gc.collect()

    assert alive() is None


def test_zero_never_releases_and_arms_no_timer(clock, monkeypatch):
    monkeypatch.setattr(model_idle, "IDLE_SECONDS", 0)
    _load(_LIVE)
    clock[0] += 10**6

    model_idle.release_idle()

    assert _loaded() == {_LIVE}
    assert _Timer.started == []


def test_one_daemon_timer_is_armed_while_a_model_is_loaded(clock):
    _load(_LIVE)
    clock[0] += 100
    _load(_LARGE)
    assert [(timer.delay, timer.daemon) for timer in _Timer.started] == [(_IDLE, True)]

    clock[0] += _IDLE - 100
    _Timer.started[0].function()  # the live model is due, the larger one in 100 s
    assert _loaded() == {_LARGE}
    assert [timer.delay for timer in _Timer.started[1:]] == [100]

    clock[0] += 100
    _Timer.started[1].function()
    assert _loaded() == set()
    assert len(_Timer.started) == 2  # nothing loaded, nothing to time


def test_the_next_use_loads_and_verifies_again_and_logs_how_long_it_took(clock, monkeypatch):
    loads = []

    def load_verified(model_id, build):
        loads.append(model_id)
        clock[0] += 2
        return (_Pipe(),)

    monkeypatch.setattr(pinned_model_registry, "load_verified", load_verified)
    monkeypatch.setattr(pipeline, "may_load", lambda model_id=_LIVE: True)
    monkeypatch.setattr(pipeline, "_TRANSFORMERS_AVAILABLE", True)
    monkeypatch.setattr(pipeline, "_whisper_retry_at", 0.0)
    monkeypatch.setattr(pipeline, "_whisper_integrity_error", None)
    monkeypatch.setattr(model_use, "holding", lambda *args, **kwargs: contextlib.nullcontext())

    assert pipeline.get_whisper_pipeline() is not None
    clock[0] += _IDLE
    model_idle.release_idle()
    assert pipeline.loaded_whisper_pipeline() is None
    assert pipeline.get_whisper_pipeline() is not None

    assert loads == [_LIVE, _LIVE]
    assert model_idle.logger.info.call_args.args == ("Speech model %s loaded again in %.1f s", _LIVE, 2.0)


def _released_while_idle(clock, model_id: str) -> bool:
    """Let far more than the idle time pass and run a release: True when *model_id* went."""
    clock[0] += _IDLE * 3
    model_idle.release_idle()
    return model_id not in _loaded()


def test_the_model_is_kept_while_the_engine_runs_it(clock):
    pipe = _load(_LIVE)

    def call(_pipe):
        assert not _released_while_idle(clock, _LIVE)

    pipeline._on_engine(pipe, 1.0, call)


def test_the_model_is_kept_while_a_file_is_decoded_for_it(clock, monkeypatch):
    pipe = _load(_LIVE)

    def decode(path, **kwargs):
        assert not _released_while_idle(clock, _LIVE)
        return pipeline.WhisperTranscription(text="", language="en", chunks=[])

    monkeypatch.setattr(pipeline, "pcm_for_model", decode)

    pipeline.transcribe_path(pipe, "recording.wav")


@pytest.mark.asyncio
async def test_the_model_is_kept_between_the_pieces_of_a_recording(clock, monkeypatch):
    pipe = _load(_LARGE)
    heard = []

    async def load_model(language=""):
        return pipe

    async def piece(*args):
        assert not _released_while_idle(clock, _LARGE)
        heard.append(args)
        return "words", 1.0

    monkeypatch.setattr(chunked_transcription, "_load_model", load_model)
    monkeypatch.setattr(chunked_transcription, "_bounded_piece", piece)
    monkeypatch.setattr(chunked_transcription, "plan_pieces", lambda energy: [(0, 1), (1, 2)])
    monkeypatch.setattr(chunked_transcription, "holds_speech", lambda levels: True)
    energy = SimpleNamespace(window_seconds=1.0, levels=[1, 1])

    await chunked_transcription.transcribe_in_pieces(
        "recording.wav", energy, language="en", piece_timeout=1.0, keep=lambda text, rms: text
    )

    assert len(heard) == 2


def test_an_old_handle_still_counts_as_use_after_a_processor_fallback(clock):
    old, fresh = _load(_LIVE), _Pipe()
    old.autobot_replaced_by = fresh  # what cpu_fallback leaves on a pipeline it replaced
    pipeline._swap_pipeline(old, fresh)
    clock[0] += _IDLE - 1
    with model_idle.in_use(old):
        assert not _released_while_idle(clock, _LIVE)


@pytest.mark.asyncio
async def test_live_speech_finding_its_model_loaded_counts_a_use(clock):
    _load(_LATVIAN)
    clock[0] += _IDLE - 1

    await recorded_model.wait_for_live_model("lv")
    clock[0] += _IDLE - 1
    model_idle.release_idle()

    assert _loaded() == {_LATVIAN}


def test_a_language_model_found_loaded_is_not_released_before_it_is_taken(clock, monkeypatch):
    pipe = _load(_LATVIAN)
    clock[0] += _IDLE - 1

    def load(model):
        clock[0] += 2
        model_idle.release_idle()
        return recorded_model._loaded.get(model.model_id), None

    monkeypatch.setattr(recorded_model, "_refusal", lambda model, recording: None)
    monkeypatch.setattr(recorded_model, "_load_language_model", load)
    own = recorded_model.language_speech_model("lv")

    assert recorded_model._language_pipeline(own, False) == (pipe, None)


def test_a_reload_is_not_due_by_the_time_of_the_copy_before_it(clock):
    model_idle._used_at[_LARGE] = clock[0] - _IDLE * 2
    with model_idle.timed(_LARGE):
        recorded_model._loaded[_LARGE] = _Pipe()
        model_idle.release_idle()

        assert _loaded() == {_LARGE}


def test_an_entry_removed_by_another_thread_does_not_break_a_release(clock, monkeypatch):
    snapshots = [{_LARGE: _Pipe()}]
    monkeypatch.setattr(model_idle, "_held", lambda: snapshots.pop() if snapshots else {})
    model_idle._used_at[_LARGE] = clock[0] - _IDLE

    model_idle.release_idle()

    assert _LARGE in model_idle._released


def test_a_forked_child_starts_without_the_parents_timer_and_uses(clock):
    pipe = _load(_LIVE)
    with model_idle.in_use(pipe):
        model_idle._reset_after_fork()

        assert (model_idle._timer, model_idle._busy) == (None, {})

    assert len(_Timer.started) == 2  # the child's first use arms its own


def test_the_released_live_model_still_stands_in_for_a_stalled_one(clock, monkeypatch):
    held = _load(_LIVE)
    assert _released_while_idle(clock, _LIVE)
    monkeypatch.setattr(model_load, "stalled", lambda model_ids: True)

    fallback = recorded_model.stalled_fallback("lv")

    assert fallback is not None and fallback[0] is held
