# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The load of a speech model, limited by stall and shared by every caller (#23783).

A first load may download the model, so its total time has no limit: it is given up on only when the model's
repository folder has not changed for ``AUTOBOT_WHISPER_LOAD_STALL_SECONDS``. Each model is judged by itself:
only a call that needs a stalled one is ended, so another model that is loaded keeps working. A thread cannot
be stopped, so the load goes on; until it ends :func:`load_left_behind` is true, which
``pipeline.whisper_engine_hung`` counts as a hung engine, so a worker holding one is replaced.

The one limit of this: bytes that only reach the transfer cache shared by all downloads are not counted,
because they cannot be told from another model's.
"""

import asyncio
import contextlib
import contextvars
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from typing import Any, Callable, Iterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.single_flight import SingleFlight
from autobot_shared.ssot_hf_models import language_speech_model

logger = get_logger(__name__)

_POLL_SECONDS = 1.0
#: The stall check's own threads: the default executor can be full of the very loads and waits it must judge.
_PROGRESS_CHECKS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="model-load-check")
#: Threads for loads and inferences alone. A hung one keeps its thread, and the callers after it wait for the
#: engine: in the default executor they would stop work that has nothing to do with speech (#20096).
_SPEECH_WORK = ThreadPoolExecutor(max_workers=16, thread_name_prefix="speech")
_flight: SingleFlight[str, Any] = SingleFlight()


class _Load:
    """One model's running load and when it last moved; one per process, whoever waits for it."""

    cached: tuple | None = None
    moved_at: float = 0.0
    left_behind: bool = False
    local_since: float | None = None  # set for a load from the cache: no bytes arrive, so only time can judge it


_loads: dict[str, _Load] = {}
#: The models the current call has had to load or wait for; None outside :func:`watching`.
_needed: ContextVar[set | None] = ContextVar("speech_models_needed", default=None)
#: The same for each shared load, which callers join after it began.
_shared_needed: dict[str, set] = {}
_loads_lock = threading.Lock()


def load_left_behind() -> bool:
    """True while a load that was given up on still holds its thread."""
    return any(load.left_behind for load in list(_loads.values()))


def stalled(repo_ids: set) -> bool:
    """True when the load of one of *repo_ids* was given up on."""
    return any((load := _loads.get(repo_id)) is not None and load.left_behind for repo_id in list(repo_ids))


@contextlib.contextmanager
def only_loader(lock: threading.Lock, repo_id: str) -> Iterator[None]:
    """Hold *lock*, the one around the load of *repo_id*. BLOCKING while another thread loads it.

    Raises ``pipeline.SpeechModelStalledError`` once that load was given up on: it may never let go (#20096).
    """
    while not lock.acquire(timeout=_POLL_SECONDS):
        if stalled({repo_id}):
            from media.audio import pipeline  # it imports this module

            raise pipeline.SpeechModelStalledError()
    try:
        yield
    finally:
        lock.release()


async def in_speech_thread(func: Callable[..., Any], *args: Any) -> Any:
    """``asyncio.to_thread`` on the threads kept for speech models."""
    run = contextvars.copy_context().run
    return await asyncio.get_running_loop().run_in_executor(_SPEECH_WORK, run, func, *args)


@contextlib.contextmanager
def watching(needed: set) -> Iterator[set]:
    """Collect in *needed* the models the block, and the threads it starts, have to wait for."""
    token = _needed.set(needed)
    try:
        yield needed
    finally:
        _needed.reset(token)


def needs(repo_id: str) -> None:
    """Said by a call before it loads *repo_id* or waits for another thread to."""
    if (needed := _needed.get()) is not None:
        needed.add(repo_id)


@contextlib.contextmanager
def loading(repo_id: str, *, local: bool = False) -> Iterator[None]:
    """Mark the load of *repo_id* as running; entered by the loading thread, one per model at a time.

    *local*: it reads the cache and downloads nothing (#20110).
    """
    needs(repo_id)
    load = _Load()
    if local:
        load.local_since = time.monotonic()
    with _loads_lock:
        _loads[repo_id] = load
    try:
        yield
    finally:
        with _loads_lock:
            if _loads.get(repo_id) is load:
                del _loads[repo_id]


def _model_cache_dirs(repo_id: str) -> list[str]:
    """The repository folder a download of *repo_id* writes into."""
    try:
        from huggingface_hub import constants
    except ImportError:
        return []
    return [os.path.join(constants.HF_HUB_CACHE, "models--" + repo_id.replace("/", "--"))]


def _cached_bytes(repo_id: str) -> tuple[int, int]:
    """``(size, blocks)`` under the model's folder, unfinished downloads included. BLOCKING.

    Blocks move when a file written out of order fills a hole and its size stays.
    """
    size = blocks = 0
    for top in _model_cache_dirs(repo_id):
        for folder, _dirs, files in os.walk(top):
            for name in files:
                try:
                    found = os.lstat(os.path.join(folder, name))
                except OSError:
                    continue  # a part file renamed while being counted
                size, blocks = size + found.st_size, blocks + found.st_blocks
    return size, blocks


async def check_load_progress() -> None:
    """Note whether each running load has moved; after the configured time without, it counts as left behind.

    The time runs from the last movement any caller saw, so a later caller does not wait the whole limit again.
    """
    for repo_id, load in list(_loads.items()):
        if load.local_since is not None:
            _judge_local(repo_id, load)
            continue
        cached = await asyncio.get_running_loop().run_in_executor(_PROGRESS_CHECKS, _cached_bytes, repo_id)
        now = time.monotonic()
        if load.cached != cached:
            load.cached, load.moved_at = cached, now
        elif not load.left_behind and now - load.moved_at >= float(env("AUTOBOT_WHISPER_LOAD_STALL_SECONDS")):
            load.left_behind = True
            logger.error("The load of %s made no progress; its thread is left behind", repo_id)


def _judge_local(repo_id: str, load: _Load) -> None:
    """Give up on a load from the cache only after its own, longer time."""
    limit = float(env("AUTOBOT_STT_LOCAL_MODEL_LOAD_SECONDS"))
    if not load.left_behind and time.monotonic() - load.local_since >= limit:
        load.left_behind = True
        logger.error("The load of %s from the cache did not finish; its thread is left behind", repo_id)


async def load_speech_model() -> Any | None:
    """The pinned live-speech pipeline, or None when it cannot load.

    Raises ``pipeline.SpeechModelStalledError`` when the load stops moving.
    """
    from media.audio import pipeline  # it imports this module

    return await _shared_load("whisper", pipeline.get_whisper_pipeline)


async def load_model_for_recording(language: str = "") -> tuple[Any | None, Any]:
    """``(pipeline, choice)`` with the model of *language* (#20110), else the recorded-file one (#23664).

    Under the same stall limit and the same errors as :func:`load_speech_model`.
    """
    from media.audio import pipeline, recorded_model  # both import this module

    def load() -> tuple[Any | None, Any]:
        with recorded_model.tracking_models():  # only inside it does the recorded-file setting apply
            return recorded_model.recorded_pipeline(pipeline.get_whisper_pipeline, language)

    own = language_speech_model(language)
    try:
        return await _shared_load("recorded" if own is None else f"recorded:{own.model_id}", load)
    except pipeline.SpeechModelStalledError:
        if fallback := recorded_model.stalled_fallback(language):
            return fallback  # noted on the recording as a failed load is
        raise


async def _shared_load(key: str, load: Callable[[], Any]) -> Any:
    """*load* in a thread, one for every caller of *key*.

    A caller that stops waiting leaves the load running for the others (``SingleFlight``), and the model's own
    lock keeps callers on different event loops from loading twice.
    """
    from media.audio import pipeline  # it imports this module

    needed = _shared_needed.setdefault(key, set())

    def watched() -> Any:
        with watching(needed):
            return load()

    task = _flight.start(key, lambda: in_speech_thread(watched))
    while not await _flight.wait(task, timeout=_POLL_SECONDS):
        await check_load_progress()
        if stalled(needed):
            raise pipeline.SpeechModelStalledError()
    return task.result()


def local_copy(model_id: str) -> str:
    """The cached directory of *model_id*: loading from it asks the hub nothing (#20110)."""
    from autobot_shared.pinned_model_registry import cached_snapshot

    if (folder := cached_snapshot(model_id)) is None:
        raise FileNotFoundError(f"{model_id} is not completely in the model cache")
    return folder
