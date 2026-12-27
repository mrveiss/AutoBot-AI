# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which speech model transcribes: the live-speech one, or another one (#23664, #20110).

Recorded files may be configured to use a larger model. A language with a model of its own
(``ssot_hf_models.LANGUAGE_SPEECH_MODELS``) uses it when it is installed and fits in memory, for live speech on a
host without a graphics card only when that is switched on; otherwise the model that would have run transcribes, and
the choice carries a note saying why. A model, once loaded, stays in memory (#20097).
:func:`recorded_pipeline` is the one place a caller asks.
"""

import contextlib
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any, Iterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.pinned_model_registry import (
    ModelIntegrityError,
    cached_snapshot,
    get_pinned_revision,
    load_verified,
)
from autobot_shared.ssot_hf_models import RECORDED_SPEECH_MODELS, LanguageSpeechModel, language_speech_model
from llm_shared.torch_loader import lazy_torch
from media.audio import model_load
from media.audio.pipeline import (
    WHISPER_LOAD_RETRY_SECONDS,
    WHISPER_MODEL,
    build_speech_pipeline,
    loaded_whisper_pipeline,
    whisper_device_kwargs,
)

logger = get_logger(__name__)

NOTE_MEMORY = "insufficient_memory"
NOTE_LOAD_FAILED = "load_failed"
NOTE_UNKNOWN = "unknown_model"
NOTE_NOT_INSTALLED = "language_model_not_installed"
NOTE_LIVE_CPU = "language_model_off_for_live"
_LOCK_POLL_SECONDS = 1.0

_loaded: dict[str, Any] = {}
_retry_at: dict[str, float] = {}  # a failed load is tried again after this moment, as in pipeline.py
_integrity_errors: dict[str, ModelIntegrityError] = {}  # remembered: a tampered model is never re-read or replaced
_locks: dict[str, threading.Lock] = {}  # one per model: a caller of a model that is loading waits for it here
#: Held over the free-memory check and the load of any of these larger models, so two cannot both pass the check.
_memory_lock = threading.Lock()
_warned: set[tuple[str, str]] = set()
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
    if whisper_device_kwargs().get("device"):
        return int(lazy_torch().cuda.mem_get_info()[0] // 2**20)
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
    if model_id in _integrity_errors:
        raise _integrity_errors[model_id]
    if (loaded := _loaded.get(model_id)) is not None:
        return loaded, None  # no lock: another model's stalled load must not hold this one up
    model_load.needs(model_id)
    with _locks.setdefault(model_id, threading.Lock()):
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
        with model_load.loading(model_id, local=local):  # limited like the live-speech model (#23783)
            (_loaded[model_id],) = load_verified(model_id, lambda revision: build_speech_pipeline(model_id, revision))
    except ModelIntegrityError as exc:
        _integrity_errors[model_id] = exc
        raise
    except Exception as exc:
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
    live = loaded_whisper_pipeline()
    return None if live is None else (live, _choice(WHISPER_MODEL, NOTE_LOAD_FAILED))


def installed(model_id: str) -> bool:
    """True when every file a load of *model_id* needs is in the local model cache; downloads nothing."""
    return cached_snapshot(model_id) is not None


def _language_pipeline(model: LanguageSpeechModel, recording: bool) -> tuple[Any | None, str | None]:
    """A language's own ``(pipeline, None)``, or ``(None, why)`` it is not used now."""
    model_id = model.model_id
    on_gpu = bool(whisper_device_kwargs().get("device"))
    if not (recording or on_gpu or env("AUTOBOT_STT_LANGUAGE_MODEL_LIVE_ON_CPU")):
        return None, NOTE_LIVE_CPU
    if model_load.stalled({model_id}):
        return None, NOTE_LOAD_FAILED
    if model_id not in _loaded and model_id not in _integrity_errors and not installed(model_id):
        return None, NOTE_NOT_INSTALLED
    estimate = model.min_free_gpu_mb if on_gpu else model.min_free_host_mb
    return load_recorded(model_id, env("AUTOBOT_STT_LANGUAGE_MODEL_MIN_FREE_MB") or estimate, local=True)


def _warn_once(model_id: str, why: str) -> None:
    """One line per process for each model and reason, not one per utterance."""
    if (model_id, why) not in _warned:
        _warned.add((model_id, why))
        logger.warning("The speech model %s is not used (%s); another one transcribes", model_id, why)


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
    _warn_once(own.model_id, why)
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
        _warn_once(choice.model_id, why)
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
