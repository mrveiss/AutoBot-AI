# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which speech model transcribes: the live-speech one, or another one (#23664, #20110).

Recorded files may be configured to use a larger model. A language with a model of its own
(``ssot_hf_models.LANGUAGE_SPEECH_MODELS``) uses it when it is installed and fits in memory, for live speech on a
host without a graphics card only when that is switched on; otherwise the model that would have run transcribes, and
the choice carries a note saying why. A model not used for a while is released (``model_idle``, #20097).

Live speech does not wait out such a model's load: :func:`run_live_inference` waits a limited time without holding
a thread, while one loader thread per model loads it.
:func:`recorded_pipeline` is the one place a caller asks.
"""

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from concurrent.futures import Future
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Iterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.pinned_model_registry import (
    ModelIntegrityError,
    cached_snapshot,
    get_pinned_revision,
    load_verified,
    verify_cached_model,
)
from autobot_shared.ssot_hf_models import RECORDED_SPEECH_MODELS, LanguageSpeechModel, language_speech_model
from llm_shared.torch_loader import lazy_torch
from media.audio import cpu_fallback, model_idle, model_load, model_use, pipeline
from media.audio.pipeline import (
    WHISPER_LOAD_RETRY_SECONDS,
    WHISPER_MODEL,
    build_speech_pipeline,
    loaded_whisper_pipeline,
    whisper_device_kwargs,
)
from media.audio.speech_models import model_folder

logger = get_logger(__name__)

NOTE_MEMORY = "insufficient_memory"
NOTE_LOAD_FAILED = "load_failed"
NOTE_UNKNOWN = "unknown_model"
NOTE_NOT_INSTALLED = "language_model_not_installed"
NOTE_LIVE_CPU = "language_model_off_for_live"
NOTE_LOADING = "language_model_loading"
_LOCK_POLL_SECONDS = 1.0

_loaded: dict[str, Any] = {}


def _swap(pipe: Any, fresh: Any) -> None:
    """Replace a pipeline that could not be moved off a failed graphics card, or drop it (#20095)."""
    for model_id in [key for key, value in _loaded.items() if value is pipe]:
        if fresh is None:
            del _loaded[model_id]
        else:
            _loaded[model_id] = fresh
            model_use.register_pipeline(fresh, model_id)


cpu_fallback.on_unusable(_swap)


def _all_loaded() -> dict[str, Any]:
    pipes = dict(_loaded)
    if (live := pipeline._whisper_pipeline) is not None:
        pipes[WHISPER_MODEL] = live
    return pipes


def loaded_devices() -> dict[str, str]:
    """The device each loaded speech model is on, for the status (#20095)."""
    return {model_id: str(getattr(pipe, "device", "cpu")) for model_id, pipe in _all_loaded().items()}


def _release(model_id: str) -> None:
    """Drop every reference this process's caches hold to *model_id*'s pipeline (#20097)."""
    if model_id == WHISPER_MODEL:
        pipe, pipeline._whisper_pipeline = pipeline._whisper_pipeline, None
        model_use.no_longer_loaded(model_id)
    else:
        pipe = _loaded.pop(model_id, None)
        _live_loads.pop(model_id, None)  # its result is the pipeline
    model_use.forget_pipeline(pipe)


def _take_back(model_id: str, pipe: Any) -> bool:
    """Put a released *pipe* that is still alive back; False when a load has to read the files instead."""
    if model_id == WHISPER_MODEL:
        if pipeline._whisper_pipeline is not None:
            return False
        try:
            model_use.stays_loaded(model_id)
        except model_use.BeingRemoved:
            return False
        pipeline._whisper_pipeline = pipe
    elif model_id in _loaded or (stamp := _file_stamp(model_id)) is None or _file_stamps.get(model_id) != stamp:
        return False  # loaded again already, or its files were removed or replaced
    else:
        _loaded[model_id] = pipe
    model_use.register_pipeline(pipe, model_id)
    return True


_retry_at: dict[str, float] = {}  # a failed load is tried again after this moment, as in pipeline.py
_integrity_errors: dict[str, ModelIntegrityError] = {}  # remembered: a tampered model is never re-read or replaced
_file_stamps: dict[str, tuple] = {}  # the files each remembered model or error came from
_locks: dict[str, threading.Lock] = {}  # one per model: a caller of a model that is loading waits for it here
#: Held over the free-memory check and the load of any of these larger models, so two cannot both pass the check.
_memory_lock = threading.Lock()
_live_loads: dict[str, Future] = {}  # the last load started for live speech, per model
_live_started_at: dict[str, float] = {}  # when that load began: the live wait counts from there, not per utterance
_live_loads_lock = threading.Lock()
_used: ContextVar[list | None] = ContextVar("recorded_models_used", default=None)


@dataclass(frozen=True)
class ModelChoice:
    model_id: str
    revision: str
    note: str | None = None  # why this is not the configured model


def _choice(model_id: str, note: str | None = None) -> ModelChoice:
    return ModelChoice(model_id, get_pinned_revision(model_id), note)


def free_memory_mb() -> int:
    """Free memory where the model would load: the GPU when the device setting picks it, else the host."""
    if cpu_fallback.load_kwargs(whisper_device_kwargs)["device"] == "cuda":
        try:
            return int(lazy_torch().cuda.mem_get_info()[0] // 2**20)
        except RuntimeError as exc:
            if not cpu_fallback.card_failed(exc):
                raise
    import psutil

    return int(psutil.virtual_memory().available // 2**20)


def for_recording() -> bool:
    """True inside :func:`tracking_models`: only there do the recorded-file settings apply, never to live speech."""
    return _used.get() is not None


def select_model() -> ModelChoice:
    """The configured model for a recording, or the live-speech one with the reason."""
    wanted = (for_recording() and env("AUTOBOT_TRANSCRIBER_RECORDED_MODEL")) or WHISPER_MODEL
    if wanted == WHISPER_MODEL:
        return _choice(WHISPER_MODEL)
    if wanted not in RECORDED_SPEECH_MODELS:
        logger.warning("Recorded-file model %r is not selectable; using %s", wanted, WHISPER_MODEL)
        return _choice(WHISPER_MODEL, NOTE_UNKNOWN)
    if time.monotonic() < _retry_at.get(wanted, 0.0):
        return _choice(WHISPER_MODEL, NOTE_LOAD_FAILED)
    return _choice(wanted)


def load_recorded(model_id: str, needed_mb: int, *, local: bool = False) -> tuple[Any | None, str | None]:
    """``(pipeline, None)``, pinned and verified, or ``(None, why)`` when it is not loaded. BLOCKING.

    *needed_mb* is the free memory asked for before loading; *local*: the load downloads nothing.
    Raises ModelIntegrityError: a tampered model is never swapped for another silently.
    """
    if not pipeline.may_load(model_id):  # not before recognition is configured, nor fetched for a provider (#24187)
        return None, NOTE_LOAD_FAILED
    if model_id in _integrity_errors:
        raise _integrity_errors[model_id]
    if (loaded := model_idle.taken(model_id, lambda: _loaded.get(model_id))) is not None:
        return loaded, None  # no lock: another model's stalled load must not hold this one up
    model_load.needs(model_id)
    with model_load.only_loader(_locks.setdefault(model_id, threading.Lock()), model_id):
        if model_id in _integrity_errors:
            raise _integrity_errors[model_id]
        if model_id in _loaded:
            return _loaded[model_id], None
        if time.monotonic() < _retry_at.get(model_id, 0.0) or not _take_memory_lock():
            return None, NOTE_LOAD_FAILED
        try:
            return _load_if_it_fits(model_id, needed_mb, local)
        finally:
            _memory_lock.release()


def _take_memory_lock() -> bool:
    """Wait for another larger model's load to end; False when a load has stalled, which may never end."""
    while not _memory_lock.acquire(timeout=_LOCK_POLL_SECONDS):
        if model_load.load_left_behind():
            return False
    return True


def _load_if_it_fits(model_id: str, needed_mb: int, local: bool) -> tuple[Any | None, str | None]:
    """The check and the load; the caller holds both locks."""
    try:
        if free_memory_mb() < needed_mb:
            return None, NOTE_MEMORY
        _file_stamps[model_id] = _file_stamp(model_id)
        # limited like the live-speech model (#23783), and marked in use so that it is not removed (#24022)
        with model_load.loading(model_id, local=local), model_use.holding(model_id, from_files=True):
            if local and not installed(model_id):  # removed since it was asked for; nothing can remove it now
                return None, NOTE_NOT_INSTALLED
            with model_idle.timed(model_id):
                build = partial(build_speech_pipeline, model_id)
                (_loaded[model_id],) = load_verified(model_id, build)
        logger.info("Speech model loaded: %s on %s", model_id, getattr(_loaded[model_id], "device", "cpu"))
        model_use.register_pipeline(_loaded[model_id], model_id)
    except model_use.BeingRemoved:
        return None, NOTE_NOT_INSTALLED  # half removed files are not a tampered model
    except ModelIntegrityError as exc:
        _integrity_errors[model_id] = exc
        mark_damaged(model_id)
        raise
    except Exception as exc:
        check_after_failed_load(model_id)
        logger.warning(
            "Could not load %s (retry in %.0fs): %s", model_id, WHISPER_LOAD_RETRY_SECONDS, type(exc).__name__
        )
        _retry_at[model_id] = time.monotonic() + WHISPER_LOAD_RETRY_SECONDS
        return None, NOTE_LOAD_FAILED
    return _loaded[model_id], None


def stalled_fallback(language: str = "") -> tuple[Any, ModelChoice] | None:
    """The loaded live-speech model in place of a wanted one whose load stalled; None when not so."""
    own = language_speech_model(language)
    wanted = {env("AUTOBOT_TRANSCRIBER_RECORDED_MODEL"), own.model_id if own else ""} - {"", WHISPER_MODEL}
    if not model_load.stalled(wanted):
        return None
    live = model_idle.taken(WHISPER_MODEL, loaded_whisper_pipeline)
    return None if live is None else (live, _choice(WHISPER_MODEL, NOTE_LOAD_FAILED))


def installed(model_id: str) -> bool:
    """True when every file a load of *model_id* needs is in the local model cache; downloads nothing."""
    return cached_snapshot(model_id) is not None


def _file_stamp(model_id: str) -> tuple | None:
    """What tells the installed files from a later set: each one's inode and change time."""
    if (folder := cached_snapshot(model_id)) is None:
        return None
    try:
        with os.scandir(folder) as entries:
            return tuple(sorted((entry.name, entry.inode(), entry.stat().st_mtime_ns) for entry in entries))
    except OSError:  # removed or replaced while it was read
        return None


#: Written in a model's folder when the files there failed their check, for every process to see.
_DAMAGED_MARK = ".autobot-damaged"
_failed_stamps: dict[str, tuple | None] = {}  # the files the last failed check in this process read
_checked_stamps: dict[str, tuple] = {}  # so that a load that keeps failing does not hash the same files again


def damaged(model_id: str) -> bool:
    """True when the files that are here now failed their check at a load. BLOCKING; nothing is hashed."""
    try:
        mark = (model_folder(model_id) / _DAMAGED_MARK).read_text(encoding="utf-8")
    except OSError:
        return False
    return mark == json.dumps(_file_stamp(model_id))


def mark_damaged(model_id: str) -> None:
    """Record that the files now in the cache failed their check. BLOCKING."""
    stamp = _failed_stamps[model_id] = _file_stamp(model_id)
    if stamp is None:
        return
    try:
        (model_folder(model_id) / _DAMAGED_MARK).write_text(json.dumps(stamp), encoding="utf-8")
    except OSError as exc:
        logger.warning("Cannot record that %s is damaged: %s", model_id, type(exc).__name__)


def repaired(model_id: str) -> None:
    """Drop the record after a download checked every file. BLOCKING."""
    try:
        (model_folder(model_id) / _DAMAGED_MARK).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Cannot clear the damaged record of %s: %s", model_id, type(exc).__name__)


def check_after_failed_load(model_id: str) -> None:
    """A load failed without naming the files: check them, once for each set of files. BLOCKING."""
    stamp = _file_stamp(model_id)
    if stamp is None or _checked_stamps.get(model_id) == stamp:
        return
    _checked_stamps[model_id] = stamp
    try:
        verify_cached_model(model_id)
    except ModelIntegrityError:
        mark_damaged(model_id)
    except Exception as exc:
        logger.warning("Could not check the files of %s: %s", model_id, type(exc).__name__)


def still_failing(model_id: str, error: Exception) -> Exception | None:
    """*error*, a failed check remembered for *model_id*; None once the files it was about changed. BLOCKING."""
    if model_id in _failed_stamps and _failed_stamps[model_id] != _file_stamp(model_id):
        del _failed_stamps[model_id]
        return None
    return error


def _forget_if_changed(model_id: str) -> None:
    """Drop this process's copy when the files it came from were removed or replaced (#24022)."""
    if model_id not in _loaded and model_id not in _integrity_errors:
        return
    if installed(model_id) and _file_stamps.get(model_id) in (None, _file_stamp(model_id)):
        return
    model_use.forget_pipeline(_loaded.pop(model_id, None))
    for remembered in (_integrity_errors, _file_stamps, _retry_at, _live_loads):
        remembered.pop(model_id, None)


model_idle.owned_by(_all_loaded, _release, _take_back)


def _refusal(model: LanguageSpeechModel, recording: bool) -> str | None:
    """Why a language's own model is not asked for at all; None when it may be."""
    model_id = model.model_id
    if not (recording or whisper_device_kwargs().get("device") or env("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_ON_CPU")):
        return NOTE_LIVE_CPU
    if model_load.stalled({model_id}):
        return NOTE_LOAD_FAILED
    _forget_if_changed(model_id)
    if model_id not in _loaded and model_id not in _integrity_errors and not installed(model_id):
        return NOTE_NOT_INSTALLED
    return None


def _load_language_model(model: LanguageSpeechModel) -> tuple[Any | None, str | None]:
    """:func:`load_recorded` for a language's own model: from the cache, with its own memory estimate. BLOCKING."""
    on_gpu = cpu_fallback.load_kwargs(whisper_device_kwargs)["device"] == "cuda"
    estimate = model.min_free_gpu_mb if on_gpu else model.min_free_host_mb
    needed = env("AUTOBOT_STT_LANGUAGE_MODEL_MIN_FREE_MB") or estimate
    return load_recorded(model.model_id, needed, local=True)


def _background_load(model: LanguageSpeechModel, *, restart: bool) -> Future:
    """The one running load of *model* for live speech; *restart*: start another when the last one has ended."""
    with _live_loads_lock:
        load = _live_loads.get(model.model_id)
        if load is None or (restart and load.done()):
            load = _live_loads[model.model_id] = Future()
            _live_started_at[model.model_id] = time.monotonic()
            # A daemon thread of its own: a load that never ends holds no pool thread and no shutdown.
            loader = threading.Thread(
                target=_load_for_live, args=(model, load), name="speech-model-loader", daemon=True
            )
            try:
                loader.start()
            except RuntimeError as exc:  # no more threads: ended, so that a later utterance tries again
                logger.warning("Could not start loading %s: %s", model.model_id, exc)
                load.set_result((None, NOTE_LOAD_FAILED))
        return load


def _load_for_live(model: LanguageSpeechModel, load: Future) -> None:
    try:
        why = _refusal(model, False)
        load.set_result((None, why) if why else _load_language_model(model))
    except BaseException as exc:  # handed to whoever waits; a tampered model is also remembered
        load.set_exception(exc)


async def wait_for_live_model(language: str) -> None:
    """Before live speech in *language*: start its own model loading and wait for a limited time from
    the start of the load, holding no thread."""
    own = language_speech_model(language)
    if own is None or for_recording():
        return
    if model_idle.taken(own.model_id, lambda: _loaded.get(own.model_id)) is not None:  # a use (#20097)
        return
    load = asyncio.wrap_future(_background_load(own, restart=True))
    load.add_done_callback(lambda ended: ended.cancelled() or ended.exception())
    limit = _live_started_at[own.model_id] + env("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_WAIT_SECONDS")
    done, _ = await asyncio.wait([load], timeout=max(0.0, limit - time.monotonic()))
    if not done:
        await model_load.check_load_progress()  # a load that never ends is in time marked as stalled


async def run_live_inference(language: str, func, *args) -> Any:
    """``pipeline.run_inference`` for speech in *language*, after :func:`wait_for_live_model`."""
    await wait_for_live_model(language)
    return await pipeline.run_inference(func, *args)


def _language_pipeline(model: LanguageSpeechModel, recording: bool) -> tuple[Any | None, str | None]:
    """A language's own ``(pipeline, None)``, or ``(None, why)`` it is not used now.

    A recording waits for the load; live speech never does here, having waited in :func:`wait_for_live_model`.
    """
    if why := _refusal(model, recording):
        return None, why
    loaded = model_idle.taken(model.model_id, lambda: _loaded.get(model.model_id))  # not released before its use
    if recording or loaded is not None or model.model_id in _integrity_errors:
        return _load_language_model(model)
    load = _background_load(model, restart=False)
    return load.result() if load.done() else (None, NOTE_LOADING)


def _log_not_used(model_id: str, why: str) -> None:
    """One line per process for each model and reason, not one per utterance."""
    message = "The speech model %s is not used (%s); another one transcribes"
    log_once(logger, logging.WARNING, f"{model_id}:{why}", message, model_id, why)


def is_own_model(pipe: Any, language: str) -> bool:
    """True when *pipe* is the loaded model of *language* itself, not one that stands in for it."""
    own = language_speech_model(language)
    return own is not None and pipe is not None and _loaded.get(own.model_id) is pipe


def recorded_pipeline(
    default_loader, language: str = "", *, recording: bool | None = None
) -> tuple[Any | None, ModelChoice]:
    """``(pipeline, choice)`` for speech in *language*; *default_loader* loads the live-speech model. BLOCKING.

    *recording*: whether this is a recorded file rather than live speech; None: :func:`for_recording`.
    """
    own = language_speech_model(language)
    if own is None:
        return _configured_pipeline(default_loader)
    pipe, why = _language_pipeline(own, for_recording() if recording is None else recording)
    if pipe is not None:
        logger.info("Transcribing %s speech with %s", language, own.model_id)
        return pipe, _choice(own.model_id)
    _log_not_used(own.model_id, why)
    pipe, choice = _configured_pipeline(default_loader)
    return pipe, replace(choice, note=choice.note or why)


def _configured_pipeline(default_loader) -> tuple[Any | None, ModelChoice]:
    """The model for speech in a language without its own: the configured recorded-file one, or the live one."""
    if for_recording() and (fallback := stalled_fallback()):
        return fallback
    choice = select_model()
    if choice.model_id != WHISPER_MODEL:
        needed = env("AUTOBOT_TRANSCRIBER_RECORDED_MODEL_MIN_FREE_MB") or RECORDED_SPEECH_MODELS[choice.model_id]
        pipe, why = load_recorded(choice.model_id, needed)
        if pipe is not None:
            return pipe, choice
        _log_not_used(choice.model_id, why)
        choice = _choice(WHISPER_MODEL, why)
    return default_loader(), choice


def note_used(choice: ModelChoice) -> None:
    used = _used.get()
    if used is not None:
        used.append(choice)


@contextlib.contextmanager
def tracking_models() -> Iterator[list[ModelChoice]]:
    """Mark the block as transcribing a recording, and collect the model choices used (worker threads included)."""
    used: list[ModelChoice] = []
    token = _used.set(used)
    try:
        yield used
    finally:
        _used.reset(token)
