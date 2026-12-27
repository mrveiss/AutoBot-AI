# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which speech model transcribes: the live-speech one, or another one (#23664, #20110).

Recorded files may be configured to use a larger model. A language with a model of its own
(``ssot_hf_models.LANGUAGE_SPEECH_MODELS``) uses it for recordings and live speech alike, when it is installed and
fits in memory; otherwise the model that would have run transcribes, and the choice carries a note saying so.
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
    get_pinned_revision,
    load_verified,
    pinned_weight_files,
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
NOTE_LANGUAGE_MODEL = "language_model_unavailable"

#: Files a load reads besides the pinned weights: without them the model is not installed.
_SUPPORT_FILES = ("config.json", "generation_config.json", "preprocessor_config.json", "tokenizer.json")

_loaded: dict[str, Any] = {}
_retry_at: dict[str, float] = {}  # a failed load is tried again after this moment, as in pipeline.py
_integrity_errors: dict[str, ModelIntegrityError] = {}  # remembered: a tampered model is never re-read or replaced
_locks: dict[str, threading.Lock] = {}  # one per model, so that one model's load never waits for another's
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
    needed = env("AUTOBOT_TRANSCRIBER_RECORDED_MODEL_MIN_FREE_MB") or RECORDED_SPEECH_MODELS[wanted]
    if wanted not in _loaded and free_memory_mb() < needed:
        logger.warning("Not enough free memory for %s; using %s", wanted, WHISPER_MODEL)
        return _choice(WHISPER_MODEL, NOTE_MEMORY)
    return _choice(wanted)


def load_recorded(model_id: str) -> Any | None:
    """The pinned, verified pipeline for *model_id*; ``None`` if it cannot load. BLOCKING.

    Raises ModelIntegrityError: a tampered model is never swapped for another silently.
    """
    if model_id in _integrity_errors:
        raise _integrity_errors[model_id]
    if (loaded := _loaded.get(model_id)) is not None:
        return loaded  # no lock: another model's stalled load must not hold this one up
    model_load.needs(model_id)
    with _locks.setdefault(model_id, threading.Lock()):
        if model_id in _integrity_errors:
            raise _integrity_errors[model_id]
        if model_id not in _loaded:
            try:
                with model_load.loading(model_id):  # the same stall limit as the live-speech model (#23783)
                    (_loaded[model_id],) = load_verified(
                        model_id, lambda revision: build_speech_pipeline(model_id, revision)
                    )
            except ModelIntegrityError as exc:
                _integrity_errors[model_id] = exc
                raise
            except Exception as exc:
                logger.warning(
                    "Could not load %s (retry in %.0fs): %s", model_id, WHISPER_LOAD_RETRY_SECONDS, type(exc).__name__
                )
                _retry_at[model_id] = time.monotonic() + WHISPER_LOAD_RETRY_SECONDS
        return _loaded.get(model_id)


def stalled_fallback() -> tuple[Any, ModelChoice] | None:
    """The loaded live-speech model in place of a configured one whose load stalled; None when not so."""
    wanted = env("AUTOBOT_TRANSCRIBER_RECORDED_MODEL")
    if not wanted or wanted == WHISPER_MODEL or not model_load.stalled({wanted}):
        return None
    live = loaded_whisper_pipeline()
    return None if live is None else (live, _choice(WHISPER_MODEL, NOTE_LOAD_FAILED))


def installed(model_id: str) -> bool:
    """True when the pinned revision of *model_id* is in the local model cache; downloads nothing."""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    revision = get_pinned_revision(model_id)
    names = (*pinned_weight_files(model_id), *_SUPPORT_FILES)
    return all(isinstance(try_to_load_from_cache(model_id, name, revision=revision), str) for name in names)


def _language_model_ready(model: LanguageSpeechModel) -> bool:
    """True when a language's own model can be asked for now; the log says why when not."""
    model_id = model.model_id
    if model_id in _integrity_errors:
        return True  # load_recorded raises it: a tampered model is never swapped for another silently
    if model_load.stalled({model_id}) or time.monotonic() < _retry_at.get(model_id, 0.0):
        return False
    if model_id in _loaded:
        return True
    if not installed(model_id):
        logger.warning("The speech model %s is not installed", model_id)
        return False
    estimate = model.min_free_gpu_mb if whisper_device_kwargs().get("device") else model.min_free_host_mb
    if free_memory_mb() < (env("AUTOBOT_STT_LANGUAGE_MODEL_MIN_FREE_MB") or estimate):
        logger.warning("Not enough free memory for %s", model_id)
        return False
    return True


def recorded_pipeline(default_loader, language: str = "") -> tuple[Any | None, ModelChoice]:
    """``(pipeline, choice)`` for speech in *language*; *default_loader* loads the live-speech model. BLOCKING."""
    own = language_speech_model(language)
    if own is None:
        return _configured_pipeline(default_loader)
    if _language_model_ready(own) and (pipe := load_recorded(own.model_id)) is not None:
        logger.info("Transcribing %s speech with %s", language, own.model_id)
        return pipe, _choice(own.model_id)
    pipe, choice = _configured_pipeline(default_loader)
    logger.warning("Transcribing %s speech with %s, not its own model", language, choice.model_id)
    return pipe, replace(choice, note=NOTE_LANGUAGE_MODEL)


def _configured_pipeline(default_loader) -> tuple[Any | None, ModelChoice]:
    """The model for speech in a language without its own: the configured recorded-file one, or the live one."""
    if for_recording() and (fallback := stalled_fallback()):
        return fallback
    choice = select_model()
    if choice.model_id != WHISPER_MODEL:
        pipe = load_recorded(choice.model_id)
        if pipe is not None:
            return pipe, choice
        choice = _choice(WHISPER_MODEL, NOTE_LOAD_FAILED)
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
