# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A language with a speech model of its own uses it, and says why when it does not (#20110)."""

import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared import model_prefetch, pinned_model_registry
from autobot_shared.logging_once import reset_log_once
from autobot_shared.pinned_model_registry import ModelIntegrityError, get_pinned_revision, pinned_weight_files
from autobot_shared.ssot_hf_models import (
    LANGUAGE_SPEECH_MODELS,
    PREFETCHED_HF_MODELS,
    SPEECH_TO_TEXT_MODEL,
    language_speech_model,
)
from media.audio import chunked_transcription, model_load, pipeline, recorded_model, speech_models

_LATVIAN = LANGUAGE_SPEECH_MODELS["lv"].model_id


@pytest.fixture
def host(monkeypatch):
    """The model is in the cache, memory is plentiful and nothing was loaded before."""
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", raising=False)
    monkeypatch.delenv("AUTOBOT_STT_LANGUAGE_MODEL_MIN_FREE_MB", raising=False)
    monkeypatch.delenv("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_WAIT_SECONDS", raising=False)
    monkeypatch.setattr(recorded_model, "_live_loads", {})
    monkeypatch.setattr(recorded_model, "_live_started_at", {})
    monkeypatch.setattr(recorded_model, "installed", lambda _model_id: True)
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 10**6)
    monkeypatch.setattr(recorded_model, "whisper_device_kwargs", lambda: {"device": "cuda"})
    monkeypatch.setattr(recorded_model, "_file_stamp", lambda _model_id: None)
    monkeypatch.setattr(recorded_model, "_file_stamps", {})
    for store in ("_loaded", "_retry_at", "_integrity_errors", "_locks"):
        monkeypatch.setattr(recorded_model, store, {})
    reset_log_once(recorded_model.logger)
    monkeypatch.setattr(recorded_model, "_memory_lock", threading.Lock())
    monkeypatch.setattr(recorded_model, "_LOCK_POLL_SECONDS", 0.01)
    monkeypatch.setattr(model_load, "_loads", {})
    load = MagicMock(return_value=("latvian-pipe",))
    monkeypatch.setattr(recorded_model, "load_verified", load)
    return load


def test_every_language_model_is_pinned_and_never_in_the_default_prefetch():
    for model in LANGUAGE_SPEECH_MODELS.values():
        assert len(get_pinned_revision(model.model_id)) == 40 and pinned_weight_files(model.model_id)
        assert model.model_id not in PREFETCHED_HF_MODELS


@pytest.mark.parametrize("code", ["lv", "lv-LV", "LV", "lat", "lav"])
def test_every_spelling_of_latvian_maps_to_the_one_model(code):
    assert language_speech_model(code) is LANGUAGE_SPEECH_MODELS["lv"]


@pytest.mark.parametrize("code", ["", None, "en", "lt", "auto"])
def test_contrast_other_languages_have_no_model_of_their_own(code):
    assert language_speech_model(code) is None


def test_latvian_uses_its_own_model_for_recordings(host):
    with recorded_model.tracking_models():
        pipe, choice = recorded_model.recorded_pipeline(MagicMock(side_effect=AssertionError("live loaded")), "lv")
    assert (pipe, choice.model_id, choice.note) == ("latvian-pipe", _LATVIAN, None)


def test_contrast_another_language_never_loads_it(host):
    pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "en")
    assert (pipe, choice.model_id, choice.note) == ("live-pipe", SPEECH_TO_TEXT_MODEL, None)
    host.assert_not_called()


@pytest.mark.parametrize(
    ("name", "value", "note"),
    [("installed", False, "language_model_not_installed"), ("free_memory_mb", 100, "insufficient_memory")],
)
def test_without_the_model_or_the_memory_the_live_model_runs_and_the_note_says_which(
    host, monkeypatch, name, value, note
):
    monkeypatch.setattr(recorded_model, name, lambda *_: value)
    pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "lv", recording=True)
    assert (pipe, choice.model_id, choice.note) == ("live-pipe", SPEECH_TO_TEXT_MODEL, note)
    host.assert_not_called()  # nothing is loaded, so nothing is downloaded


def test_a_load_that_fails_falls_back_with_the_note(host):
    host.side_effect = OSError("no such file")
    pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "lv", recording=True)
    assert (pipe, choice.note) == ("live-pipe", "load_failed")


def test_a_tampered_model_is_refused_not_replaced(host):
    host.side_effect = ModelIntegrityError("digest")
    for _ in range(2):
        with pytest.raises(ModelIntegrityError):
            recorded_model.recorded_pipeline(MagicMock(), "lv", recording=True)
    assert host.call_count == 1


def test_a_partly_downloaded_model_is_not_installed(monkeypatch, tmp_path):
    hub = pytest.importorskip("huggingface_hub")
    entry = pinned_model_registry._REGISTRY[_LATVIAN]
    needed = {*entry.weight_digests, *entry.load_files}
    cached = needed - {"vocab.json"}
    monkeypatch.setattr(
        hub, "try_to_load_from_cache", lambda _repo, name, **_: str(tmp_path / name) if name in cached else None
    )
    assert not recorded_model.installed(_LATVIAN)
    cached.add("vocab.json")
    assert pinned_model_registry.cached_snapshot(_LATVIAN) == str(tmp_path)


@pytest.mark.parametrize(
    ("model_id", "source", "extra"),
    [
        (_LATVIAN, "/cache/snapshot", {"device": "cpu", "torch_dtype": "float32"}),
        (SPEECH_TO_TEXT_MODEL, "/cache/snapshot", {"device": "cpu"}),
    ],
)
def test_the_language_model_is_loaded_from_the_cached_directory_only(monkeypatch, model_id, source, extra):
    built = MagicMock()
    monkeypatch.setattr(pipeline, "hf_pipeline", built)
    monkeypatch.setattr(pipeline, "whisper_device_kwargs", dict)
    monkeypatch.setattr(pinned_model_registry, "cached_snapshot", lambda _id: "/cache/snapshot")
    pipeline.build_speech_pipeline(model_id, "rev")
    built.assert_called_once_with("automatic-speech-recognition", model=source, revision="rev", **extra)


@pytest.mark.parametrize("model_id", [_LATVIAN, SPEECH_TO_TEXT_MODEL])
def test_without_a_complete_copy_a_model_is_never_asked_of_the_hub(monkeypatch, model_id):
    built = MagicMock()
    monkeypatch.setattr(pipeline, "hf_pipeline", built)
    monkeypatch.setattr(pinned_model_registry, "cached_snapshot", lambda _id: None)
    with pytest.raises(FileNotFoundError):
        pipeline.build_speech_pipeline(model_id, "rev")
    built.assert_not_called()


@pytest.mark.parametrize(("recording", "switch", "used"), [(True, "0", True), (False, "0", False), (False, "1", True)])
def test_without_a_graphics_card_live_speech_uses_it_only_when_switched_on(host, monkeypatch, recording, switch, used):
    monkeypatch.setattr(recorded_model, "whisper_device_kwargs", dict)
    monkeypatch.setenv("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_ON_CPU", switch)
    monkeypatch.setattr(recorded_model, "_loaded", {_LATVIAN: "latvian-pipe"})
    _pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "lv", recording=recording)
    assert (choice.model_id == _LATVIAN) is used
    assert choice.note == (None if used else "language_model_off_for_live")


def _in_thread(run, name: str) -> threading.Thread:
    thread = threading.Thread(target=run, name=name, daemon=True)
    thread.start()
    return thread


def _recording(language: str, results: list):
    def run() -> None:
        with recorded_model.tracking_models():
            results.append(recorded_model.recorded_pipeline(lambda: "live-pipe", language))

    return run


def _reached(monkeypatch, owner, name: str, thread_name: str) -> threading.Event:
    """Set when the thread *thread_name* calls ``owner.name``."""
    reached, real = threading.Event(), getattr(owner, name)

    def watched(*args):
        if threading.current_thread().name == thread_name:
            reached.set()
        return real(*args)

    monkeypatch.setattr(owner, name, watched)
    return reached


def _blocked_load(host, monkeypatch) -> tuple[threading.Event, threading.Event]:
    """The load says when it has started, takes the free memory, and ends when told to."""
    loading, finish = threading.Event(), threading.Event()

    def slow_load(*_args):
        monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 100)
        loading.set()
        assert finish.wait(30)
        return ("latvian-pipe",)

    host.side_effect = slow_load
    return loading, finish


def test_a_second_recording_during_the_first_load_waits_for_the_model(host, monkeypatch):
    loading, finish = _blocked_load(host, monkeypatch)
    results: list = []
    first = _in_thread(_recording("lv", results), "first")
    assert loading.wait(5)
    second_waits = _reached(monkeypatch, model_load, "needs", "second")  # the last step before the model's lock
    second = _in_thread(_recording("lv", results), "second")
    assert second_waits.wait(5)
    finish.set()
    first.join(5)
    second.join(5)
    assert [(pipe, choice.note) for pipe, choice in results] == [("latvian-pipe", None)] * 2
    assert host.call_count == 1


def test_two_larger_models_cannot_both_pass_the_memory_check(host, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", "openai/whisper-small")
    loading, finish = _blocked_load(host, monkeypatch)
    latvian: list = []
    other: list = []
    first = _in_thread(_recording("lv", latvian), "first")
    assert loading.wait(5)
    second_waits = _reached(monkeypatch, recorded_model, "_take_memory_lock", "second")
    second = _in_thread(_recording("en", other), "second")
    assert second_waits.wait(5)
    finish.set()
    first.join(5)
    second.join(5)
    assert (other[0][0], other[0][1].note) == ("live-pipe", "insufficient_memory")
    assert host.call_count == 1


def test_a_stalled_load_of_another_model_does_not_hold_speech_up(host, monkeypatch):
    assert recorded_model._memory_lock.acquire(blocking=False)  # held by the load that never ends
    monkeypatch.setattr(model_load, "load_left_behind", lambda: True)
    results: list = []
    _in_thread(_recording("lv", results), "first").join(5)
    assert [(pipe, choice.note) for pipe, choice in results] == [("live-pipe", "load_failed")]
    host.assert_not_called()


def _live_choice():
    pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "lv")
    return pipe, choice.note


async def _live_utterance():
    return await asyncio.wait_for(recorded_model.run_live_inference("lv", _live_choice), 10)


def _loader_ended() -> None:
    recorded_model._live_loads[_LATVIAN].result(timeout=5)


@pytest.mark.asyncio
async def test_a_load_longer_than_the_limit_gives_the_usual_models_text_and_goes_on(host, monkeypatch):
    monkeypatch.setenv("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_WAIT_SECONDS", "0")
    _loading, finish = _blocked_load(host, monkeypatch)
    try:
        assert await _live_utterance() == ("live-pipe", "language_model_loading")
    finally:
        finish.set()
    _loader_ended()
    assert await _live_utterance() == ("latvian-pipe", None)
    assert host.call_count == 1


@pytest.mark.asyncio
async def test_a_load_within_the_limit_gives_the_language_model(host):
    assert await _live_utterance() == ("latvian-pipe", None)


@pytest.mark.asyncio
async def test_a_hung_load_ends_in_the_usual_models_text_not_in_a_503(host, monkeypatch):
    from api import voice

    monkeypatch.setenv("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_WAIT_SECONDS", "0")
    monkeypatch.setenv("AUTOBOT_STT_LOCAL_MODEL_LOAD_SECONDS", "0")  # hung: marked stalled at the first look
    monkeypatch.setattr(pipeline, "get_whisper_pipeline", lambda: "live-pipe")
    monkeypatch.setattr(voice, "_whisper_sync", lambda pipe, *_args: {"text": pipe})
    loading, finish = _blocked_load(host, monkeypatch)
    try:
        for _utterance in range(2):
            answer = await asyncio.wait_for(voice._transcribe_with_whisper(b"audio", "audio/wav", "lv"), 10)
            assert answer == {"text": "live-pipe"}
            assert loading.wait(5)
    finally:
        finish.set()
        _loader_ended()


@pytest.mark.asyncio
async def test_the_wait_counts_from_the_start_of_the_load_not_from_each_utterance(host, monkeypatch):
    monkeypatch.setenv("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_WAIT_SECONDS", "0")
    loading, finish = _blocked_load(host, monkeypatch)
    try:
        await _live_utterance()
        assert loading.wait(5)
        monkeypatch.setenv("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_WAIT_SECONDS", "3600")
        recorded_model._live_started_at[_LATVIAN] -= 3600
        assert await asyncio.wait_for(_live_utterance(), 10) == ("live-pipe", "language_model_loading")
    finally:
        finish.set()
        _loader_ended()


@pytest.mark.asyncio
async def test_a_loader_thread_that_cannot_start_is_no_load_that_runs_for_ever(host, monkeypatch):
    class NoThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(recorded_model, "threading", SimpleNamespace(Thread=NoThread))
        await recorded_model.wait_for_live_model("lv")
    assert recorded_model._live_loads[_LATVIAN].result(timeout=0) == (None, "load_failed")


@pytest.mark.asyncio
async def test_waiting_utterances_start_one_load_and_hold_no_pool_thread(host, monkeypatch):
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
    loading, finish = _blocked_load(host, monkeypatch)
    started, real = [], recorded_model._background_load

    def watched(model, *, restart):
        if restart:
            started.append(model.model_id)
        return real(model, restart=restart)

    monkeypatch.setattr(recorded_model, "_background_load", watched)
    utterances = [asyncio.ensure_future(_live_utterance()) for _ in range(2)]
    try:
        while len(started) < 2:  # both are now waiting for the load
            await asyncio.sleep(0)
        assert loading.wait(5)
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "other speech"), 5) == "other speech"
    finally:
        finish.set()
    assert await asyncio.gather(*utterances) == [("latvian-pipe", None)] * 2
    assert host.call_count == 1


def test_a_stalled_language_model_gives_way_to_the_loaded_usual_one(host, monkeypatch):
    monkeypatch.setattr(model_load, "stalled", lambda ids: _LATVIAN in ids)
    monkeypatch.setattr(recorded_model, "loaded_whisper_pipeline", lambda: "live-pipe")
    pipe, choice = recorded_model.stalled_fallback("lv")
    assert (pipe, choice.model_id, choice.note) == ("live-pipe", SPEECH_TO_TEXT_MODEL, "load_failed")
    assert recorded_model.stalled_fallback("en") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("local_limit", "given_up"), [("1800", False), ("0", True)])
async def test_a_load_from_the_cache_is_judged_by_time_not_by_arriving_bytes(host, monkeypatch, local_limit, given_up):
    monkeypatch.setenv("AUTOBOT_WHISPER_LOAD_STALL_SECONDS", "0")
    monkeypatch.setenv("AUTOBOT_STT_LOCAL_MODEL_LOAD_SECONDS", local_limit)
    with model_load.loading(_LATVIAN, local=True):
        for _ in range(2):  # the byte check would give up on the second look: nothing arrives
            await model_load.check_load_progress()
        assert model_load.stalled({_LATVIAN}) is given_up


def test_the_reason_is_logged_once_not_at_every_utterance(host, monkeypatch):
    monkeypatch.setattr(recorded_model, "installed", lambda _id: False)
    with patch.object(recorded_model.logger, "log") as log:
        for _ in range(3):
            recorded_model.recorded_pipeline(lambda: "live-pipe", "lv")
    assert log.call_count == 1


def test_the_note_the_usual_choice_already_carries_is_kept(host, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", "openai/whisper-small")
    monkeypatch.setattr(recorded_model, "installed", lambda _id: False)
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 100)
    with recorded_model.tracking_models():
        _pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "lv")
    assert choice.note == "insufficient_memory"


def test_the_whisper_provider_passes_the_language_on(monkeypatch):
    from voice_processing.providers import whisper_provider

    asked = []
    monkeypatch.setattr(whisper_provider, "recorded_pipeline", lambda _l, language: asked.append(language) or (1, None))
    monkeypatch.setattr(whisper_provider, "long_recording_spans", lambda _path: None)
    monkeypatch.setattr(whisper_provider.WhisperProvider, "_segments_of", lambda *_: [])
    monkeypatch.setattr(whisper_provider, "note_used", lambda _choice: None)
    assert whisper_provider.WhisperProvider()._transcribe_blocking("a.wav", "lv") == []
    assert asked == ["lv"]


@pytest.mark.asyncio
async def test_chunked_transcription_asks_for_the_language_of_the_recording(monkeypatch):
    load = AsyncMock(return_value=(None, MagicMock(note=None)))
    monkeypatch.setattr(chunked_transcription, "load_model_for_recording", load)
    answer = await chunked_transcription.transcribe_in_pieces(
        "a.wav", MagicMock(), language="lv", piece_timeout=1.0, keep=lambda text, _rms: text
    )
    assert answer is None
    load.assert_awaited_once_with("lv")


@pytest.mark.asyncio
async def test_transcribe_file_asks_as_a_recording_in_the_language_given(monkeypatch):
    asked = []

    def choose(_loader, language, *, recording):
        asked.append((language, recording))
        return None, None

    monkeypatch.setattr(recorded_model, "recorded_pipeline", choose)
    assert await asyncio.wait_for(pipeline.transcribe_file("a.wav", language="lv"), 5) is None
    assert asked == [("lv", True)]


def test_the_voice_route_asks_for_the_model_of_the_requested_language(monkeypatch):
    from api import voice

    asked = []

    def choose(_loader, language):
        asked.append(language)
        return "pipe", None

    monkeypatch.setattr(recorded_model, "recorded_pipeline", choose)
    monkeypatch.setattr(voice, "_whisper_sync", lambda pipe, *_args: {"text": pipe})
    assert voice._load_and_transcribe(b"audio", "audio/wav", "lv") == {"text": "pipe"}
    assert asked == ["lv"]


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], tuple(m for m in PREFETCHED_HF_MODELS if m != SPEECH_TO_TEXT_MODEL)),
        (["--speech"], PREFETCHED_HF_MODELS),
        (["--language", "lv"], (_LATVIAN,)),
    ],
)
def test_the_prefetch_fetches_a_speech_model_only_when_asked(monkeypatch, argv, expected):
    ran = []
    monkeypatch.setattr(model_prefetch, "run", lambda models, **_: ran.append(tuple(models)) or [])
    assert model_prefetch.main(argv) == 0
    assert ran == [tuple(expected)]


@pytest.mark.parametrize(
    ("content", "taken_over", "local"),
    [
        ('{"asr_provider": "none"}', True, True),
        ('{"asr_provider": null}', True, True),
        ("{}", True, False),
        ('{"asr_provider": ""}', True, False),
        (None, False, True),
        (None, True, False),
    ],
)
def test_the_prefetch_reads_the_speech_choice_as_the_backend_does(monkeypatch, tmp_path, content, taken_over, local):
    choice, record = tmp_path / "choice.json", tmp_path / "taken_over"
    if content is not None:
        choice.write_text(content, encoding="utf-8")
    if taken_over:
        record.write_text("taken over", encoding="utf-8")
    monkeypatch.setattr(model_prefetch, "_choice_file", lambda: choice)
    monkeypatch.setattr(model_prefetch, "_taken_over_record", lambda: record)
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "none")

    assert model_prefetch._local_recognition_chosen() is local


def test_the_prefetch_counts_the_record_beside_the_choice_file(monkeypatch, tmp_path):
    (tmp_path / "speech_recognition.saved").write_text("taken over", encoding="utf-8")
    monkeypatch.setattr(model_prefetch, "_choice_file", lambda: tmp_path / "choice.json")
    monkeypatch.setattr(model_prefetch, "_taken_over_record", lambda: tmp_path / "absent")
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "none")

    assert model_prefetch._local_recognition_chosen() is False


@pytest.mark.parametrize(("cached", "said"), [(None, True), ("/cache/snapshot", False)])
def test_the_prefetch_says_the_chosen_model_is_missing_and_fetches_nothing(monkeypatch, capsys, cached, said):
    ran = []
    monkeypatch.setattr(model_prefetch, "run", lambda models, **_: ran.extend(models) or [])
    monkeypatch.setattr(model_prefetch, "_local_recognition_chosen", lambda: True)
    monkeypatch.setattr(model_prefetch, "cached_snapshot", lambda _id: cached)

    assert model_prefetch.main([]) == 0

    assert SPEECH_TO_TEXT_MODEL not in ran
    assert (f"SKIPPED {SPEECH_TO_TEXT_MODEL}" in capsys.readouterr().out) is said


@pytest.mark.parametrize(("change", "kept"), [(False, True), (True, False)])
def test_a_loaded_model_is_dropped_when_its_files_were_replaced(monkeypatch, tmp_path, change, kept):
    weights = tmp_path / "model.safetensors"
    weights.write_bytes(b"one")
    monkeypatch.setattr(recorded_model, "cached_snapshot", lambda _id: str(tmp_path))
    monkeypatch.setattr(recorded_model, "_loaded", {_LATVIAN: "latvian-pipe"})
    monkeypatch.setattr(recorded_model, "_file_stamps", {_LATVIAN: recorded_model._file_stamp(_LATVIAN)})
    if change:
        os.utime(weights, ns=(1, 1))
    recorded_model._forget_if_changed(_LATVIAN)
    assert (_LATVIAN in recorded_model._loaded) is kept


def test_a_folder_that_vanishes_while_read_has_no_stamp(monkeypatch, tmp_path):
    monkeypatch.setattr(recorded_model, "cached_snapshot", lambda _id: str(tmp_path / "gone"))
    assert recorded_model._file_stamp(_LATVIAN) is None


@pytest.mark.parametrize("removal", ["running", "done"])
def test_a_load_that_meets_a_removal_reads_as_not_installed(host, monkeypatch, tmp_path, removal):
    monkeypatch.setattr(speech_models, "model_cache_root", lambda: tmp_path)
    speech_models.model_folder(_LATVIAN).mkdir(parents=True)
    lock = None
    if removal == "running":
        lock = speech_models.try_model_lock(_LATVIAN, speech_models.USE_LOCK)
    else:  # it ended between the question whether the model is installed and the load
        monkeypatch.setattr(recorded_model, "installed", MagicMock(side_effect=[True, False]))
    try:
        pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "lv", recording=True)
    finally:
        if lock is not None:
            os.close(lock)
    assert (pipe, choice.note) == ("live-pipe", "language_model_not_installed")
    assert not recorded_model._retry_at and not recorded_model._integrity_errors and not recorded_model._loaded


def test_the_prefetch_leaves_a_model_to_the_download_that_holds_it(monkeypatch, tmp_path):
    fetched = MagicMock()
    monkeypatch.setattr(model_prefetch, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(model_prefetch, "_fetch_and_verify", fetched)

    with model_prefetch._files_lock(SPEECH_TO_TEXT_MODEL) as mine:
        lines = model_prefetch.run([SPEECH_TO_TEXT_MODEL], check_only=False, retries=0, delay=0)

    assert mine and lines[0].startswith("SKIPPED ")
    fetched.assert_not_called()


def test_the_prefetch_fetches_on_a_file_system_without_locks(monkeypatch, tmp_path):
    fetched = MagicMock()
    monkeypatch.setattr(model_prefetch, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(model_prefetch, "_fetch_and_verify", fetched)
    monkeypatch.setattr(model_prefetch.fcntl, "flock", MagicMock(side_effect=OSError("no locks available")))

    lines = model_prefetch.run([SPEECH_TO_TEXT_MODEL], check_only=False, retries=0, delay=0)

    assert lines[0].startswith("OK ")
    fetched.assert_called_once()
