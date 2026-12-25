# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The load of a speech model, limited by stall and shared by every caller (#23783).

A first load may download the model, so its total time has no limit: it is given up on only when the model
caches have not changed for ``AUTOBOT_WHISPER_LOAD_STALL_SECONDS``. A thread cannot be stopped, so the load
goes on; until it ends :func:`load_left_behind` is true, which ``pipeline.whisper_engine_hung`` counts as a
hung engine, so a worker holding one is replaced.
"""

import asyncio
import contextlib
import os
import threading
import time
from typing import Any, Callable, Iterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.single_flight import SingleFlight

logger = get_logger(__name__)

_POLL_SECONDS = 1.0
_flight: SingleFlight[str, Any] = SingleFlight()


class _Progress:
    """The loads now running and when they last moved; one per process, whoever waits for them."""

    repo_ids: tuple[str, ...] = ()
    size: int = -1
    moved_at: float | None = None
    left_behind: bool = False


_progress = _Progress()
_running_lock = threading.Lock()  # the live-speech and the recorded-file model load under different locks


def load_left_behind() -> bool:
    """True while a load that was given up on still holds its thread."""
    return _progress.left_behind


@contextlib.contextmanager
def loading(repo_id: str) -> Iterator[None]:
    """Mark the load of *repo_id* as running; entered by the loading thread."""
    with _running_lock:
        _progress.repo_ids = (*_progress.repo_ids, repo_id)
        _progress.size, _progress.moved_at = -1, None
    try:
        yield
    finally:
        with _running_lock:
            running = list(_progress.repo_ids)
            running.remove(repo_id)
            _progress.repo_ids, _progress.moved_at, _progress.left_behind = tuple(running), None, False


def _model_cache_dirs(repo_ids: tuple[str, ...]) -> list[str]:
    """Where a download of *repo_ids* writes: their repository folders, and the transfer cache beside them."""
    try:
        from huggingface_hub import constants
    except ImportError:
        return []
    xet = getattr(constants, "HF_XET_CACHE", None)
    folders = [os.path.join(constants.HF_HUB_CACHE, "models--" + repo.replace("/", "--")) for repo in repo_ids]
    return [*folders, *([xet] if xet else [])]


def _cached_bytes(repo_ids: tuple[str, ...]) -> int:
    """Bytes under the model caches, unfinished downloads included. BLOCKING."""
    total = 0
    for top in _model_cache_dirs(repo_ids):
        for folder, _dirs, files in os.walk(top):
            for name in files:
                try:
                    total += os.lstat(os.path.join(folder, name)).st_size
                except OSError:
                    continue  # a part file renamed while being counted
    return total


async def check_load_progress() -> None:
    """Note whether the running load has moved; after the configured time without, it counts as left behind.

    The time runs from the last movement any caller saw, so a later caller does not wait the whole limit again.
    """
    repo_ids = _progress.repo_ids
    if not repo_ids:
        return
    size = await asyncio.to_thread(_cached_bytes, repo_ids)
    now = time.monotonic()
    if _progress.repo_ids != repo_ids:
        return  # a load began or ended while being measured
    if _progress.moved_at is None or size != _progress.size:
        _progress.size, _progress.moved_at = size, now
    elif not _progress.left_behind and now - _progress.moved_at >= float(env("AUTOBOT_WHISPER_LOAD_STALL_SECONDS")):
        _progress.left_behind = True
        logger.error("The load of %s made no progress; its thread is left behind", ", ".join(repo_ids))


async def load_speech_model() -> Any | None:
    """The pinned live-speech pipeline, or None when it cannot load.

    Raises ``pipeline.SpeechModelStalledError`` when the load stops moving.
    """
    from media.audio import pipeline  # it imports this module

    return await _shared_load("whisper", pipeline.get_whisper_pipeline)


async def load_model_for_recording() -> tuple[Any | None, Any]:
    """``(pipeline, choice)`` with the recorded-file model when one is set and fits (#23664).

    Under the same stall limit and the same errors as :func:`load_speech_model`.
    """
    from media.audio import pipeline, recorded_model  # both import this module

    def load() -> tuple[Any | None, Any]:
        with recorded_model.tracking_models():  # only inside it does the recorded-file setting apply
            return recorded_model.recorded_pipeline(pipeline.get_whisper_pipeline)

    return await _shared_load("recorded", load)


async def _shared_load(key: str, load: Callable[[], Any]) -> Any:
    """*load* in a thread, one for every caller of *key*.

    A caller that stops waiting leaves the load running for the others (``SingleFlight``), and the model's own
    lock keeps callers on different event loops from loading twice.
    """
    from media.audio import pipeline  # it imports this module

    task = _flight.start(key, lambda: asyncio.to_thread(load))
    while not await _flight.wait(task, timeout=_POLL_SECONDS):
        await check_load_progress()
        if load_left_behind():
            raise pipeline.SpeechModelStalledError()
    return task.result()
