# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which downloadable speech models are being loaded or transcribing, in any process (#24022).

A shared file lock while the work runs, and a mark in Redis that outlasts it for a while and expires by
itself, so a process that dies leaves nothing behind. Removal is refused while either is there. The default
model keeps its shared lock as long as it is in memory: until it is released as unused (#20097).
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from typing import Any, Iterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.redis_client import get_redis_client
from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_MODEL, is_language_speech_model
from media.audio.speech_models import USE_LOCK, model_folder, try_model_lock

logger = get_logger(__name__)

_KEY = "autobot:speech_models:in_use:{}"
_model_of_pipe: dict[int, str] = {}  # the model each loaded pipeline runs
_locks_of_loaded: dict[str, int] = {}  # the shared lock of each model that stays loaded


class BeingRemoved(RuntimeError):
    """A removal holds the model's files, so nothing new may be read from them."""


def register_pipeline(pipe: Any, model_id: str) -> None:
    _model_of_pipe[id(pipe)] = model_id


def forget_pipeline(pipe: Any) -> None:
    _model_of_pipe.pop(id(pipe), None)


def model_of(pipe: Any) -> str | None:
    """The model a registered pipeline runs; None for any other object."""
    return _model_of_pipe.get(id(pipe))


def stays_loaded(model_id: str) -> None:
    """Keep *model_id*'s shared lock until :func:`no_longer_loaded` or the end of the process.

    Call it inside :func:`holding` with *from_files*, so that no removal can be under way.
    """
    if model_id not in _locks_of_loaded and (lock := _use_lock(model_id)) is not None:
        _locks_of_loaded[model_id] = lock


def no_longer_loaded(model_id: str) -> None:
    if (lock := _locks_of_loaded.pop(model_id, None)) is not None:
        os.close(lock)


def mark_key(model_id: str) -> str:
    """The Redis key that says *model_id* was in use a moment ago."""
    return _KEY.format(model_id)


def _ttl() -> int:
    return env("AUTOBOT_STT_MODEL_IN_USE_TTL_SECONDS")


def _mark(model_id: str) -> None:
    try:
        client = get_redis_client(database="main")
        if client is None:
            raise ConnectionError("no Redis client")
        client.set(mark_key(model_id), "1", ex=_ttl())
    except Exception as exc:  # transcription never fails because the mark could not be written
        log_once(logger, logging.WARNING, "speech-model-use", "Cannot mark a speech model in use: %s", exc)


def _use_lock(model_id: str) -> int | None:
    """The shared lock every use holds; None when there is nothing to lock or it cannot be taken.

    Raises :class:`BeingRemoved` when a removal holds it: the only holder that shuts a shared lock out.
    """
    if not model_folder(model_id).is_dir():
        return None  # nothing on disk that a removal could take away
    try:
        lock = try_model_lock(model_id, USE_LOCK, shared=True)
    except OSError as exc:  # a cache this process cannot write: nobody can remove from it here either
        log_once(logger, logging.WARNING, "speech-model-lock", "Cannot lock a speech model: %s", exc)
        return None
    if lock is None:
        raise BeingRemoved(model_id)
    return lock


def _keep_marked(model_id: str, done: threading.Event, lock: int | None) -> None:
    """Renew the mark while the use runs. The lock is released only after the last mark is written."""
    try:
        _mark(model_id)
        while not done.wait(_ttl() / 3):
            _mark(model_id)
        _mark(model_id)
    finally:
        if lock is not None:
            os.close(lock)


@contextlib.contextmanager
def holding(model_id: str | None, *, from_files: bool = False) -> Iterator[None]:
    """Mark *model_id* in use for the block; only the default model and a language's own are marked.

    The block never waits for Redis. A use takes the shared file lock before it starts and gives it up
    only after its last mark was written or failed; a removal takes that lock exclusively first and reads
    the mark second, and refuses when it cannot read it. So no removal starts under a use that got the
    lock. A use that arrives while a removal already holds it does not get it: with *from_files* that
    raises :class:`BeingRemoved`; otherwise the copy already in memory goes on transcribing while its
    files are deleted.
    """
    if not model_id or not (model_id == SPEECH_TO_TEXT_MODEL or is_language_speech_model(model_id)):
        yield
        return
    done = threading.Event()
    try:
        lock = _use_lock(model_id)
    except BeingRemoved:
        if from_files:
            raise
        lock = None
    try:
        threading.Thread(target=_keep_marked, args=(model_id, done, lock), name="speech-model-use", daemon=True).start()
    except RuntimeError as exc:  # no more threads: the lock still covers this use
        log_once(logger, logging.WARNING, "speech-model-mark", "Cannot mark a speech model in use: %s", exc)
        try:
            yield
        finally:
            if lock is not None:
                os.close(lock)
        return
    try:
        yield
    finally:
        done.set()


def transcribing(pipe: Any) -> contextlib.AbstractContextManager[None]:
    return holding(model_of(pipe))
