# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A local speech model that has not been used for a while is released; the next use loads it again (#20097).

The caches belong to :mod:`media.audio.recorded_model`, which registers them with :func:`owned_by`. One daemon
timer per process, armed only while a model is loaded, drops what is due. A model is never due while it is in
use (:func:`in_use`). A caller may still hold a pipeline that was dropped: it stays valid, and a use while the
object is still alive puts that same copy back, so a second one is never loaded beside it.
"""

from __future__ import annotations

import contextlib
import gc
import os
import sys
import threading
import time
import weakref
from typing import Any, Callable, Iterator

from autobot_shared.env_registry import env
from autobot_shared.free_heap import return_free_heap
from autobot_shared.logging_manager import get_logger
from media.audio import cpu_fallback, model_use

logger = get_logger(__name__)

#: Seconds without use after which a loaded model is released; 0 keeps every model until the process ends.
IDLE_SECONDS = env("AUTOBOT_STT_MODEL_IDLE_SECONDS")
_SOONEST_SECONDS = 1.0

_lock = threading.Lock()
_used_at: dict[str, float] = {}
_busy: dict[str, int] = {}  # uses under way, per model
#: The models released and not loaded again since, each with a weak reference to the dropped pipeline, or None.
_released: dict[str, Any] = {}
_timer: threading.Timer | None = None

_held: Callable[[], dict[str, Any]] = dict
_drop: Callable[[str], None] = lambda model_id: None
_take_back: Callable[[str, Any], bool] = lambda model_id, pipe: False


def owned_by(
    held: Callable[[], dict[str, Any]], drop: Callable[[str], None], take_back: Callable[[str, Any], bool]
) -> None:
    """The caches: *held* lists the loaded models, *drop* forgets one, *take_back* puts a dropped one back."""
    global _held, _drop, _take_back  # noqa: PLW0603
    _held, _drop, _take_back = held, drop, take_back


def taken(model_id: str, read: Callable[[], Any]) -> Any | None:
    """The pipeline *read* finds in its cache, or the dropped copy still alive; either way it counts as used."""
    with _lock:
        pipe = read()
        if pipe is None:
            pipe = _revived(model_id)
        if pipe is not None:
            _touch(model_id)
    return pipe


@contextlib.contextmanager
def in_use(pipe: Any) -> Iterator[None]:
    """*pipe*'s model is not released during the block, and its idle time starts when the block ends."""
    with _lock:
        pipe = cpu_fallback._current(pipe)  # a caller may still pass the handle a processor fallback replaced
        model_id = model_use.model_of(pipe) or _revive_copy(pipe)
        if model_id is not None:
            _busy[model_id] = _busy.get(model_id, 0) + 1
            _touch(model_id)
    try:
        yield
    finally:
        if model_id is not None:
            _done(model_id)


def _done(model_id: str) -> None:
    with _lock:
        left = _busy.pop(model_id, 1) - 1
        if left > 0:
            _busy[model_id] = left
        _touch(model_id)


@contextlib.contextmanager
def timed(model_id: str) -> Iterator[None]:
    """Around a load: a loaded model counts as used, and one that had been released logs what the load took."""
    started = time.monotonic()
    with _lock:
        _used_at.pop(model_id, None)  # the time of an earlier copy must not make this load look due
    yield
    with _lock:
        if model_id not in _held():
            return
        _touch(model_id)
        again = model_id in _released
        _released.pop(model_id, None)
    if again:
        logger.info("Speech model %s loaded again in %.1f s", model_id, time.monotonic() - started)


def _touch(model_id: str) -> None:
    _used_at[model_id] = time.monotonic()
    _arm(IDLE_SECONDS)


def _revived(model_id: str) -> Any | None:
    ref = _released.get(model_id)
    pipe = ref() if ref is not None else None
    if pipe is None or not _take_back(model_id, pipe):
        return None
    del _released[model_id]
    return pipe


def _revive_copy(pipe: Any) -> str | None:
    """The model of a dropped *pipe* a caller still holds and now uses again; None for any other object."""
    for model_id, ref in list(_released.items()):
        if ref is not None and ref() is pipe:
            return model_id if _revived(model_id) is not None else None
    return None


def release_idle() -> None:
    """Release every model that has not been used for the idle time. BLOCKING."""
    while IDLE_SECONDS > 0:
        before = _memory_mb()
        if (gone := _drop_one()) is None:
            return
        _give_back()
        _report(*gone, before)


def _drop_one() -> tuple[str, float] | None:
    """Drop one model that is due: ``(model, seconds unused)``, or None. Keeps no reference to its pipeline."""
    with _lock:
        now, held = time.monotonic(), _held()  # one snapshot: another thread may remove an entry meanwhile
        for model_id, pipe in held.items():
            if _busy.get(model_id) or now - _used_at.setdefault(model_id, now) < IDLE_SECONDS:
                continue
            _released[model_id] = _weakly(pipe)
            del held, pipe  # nothing here may keep the model alive
            _drop(model_id)
            return model_id, now - _used_at.pop(model_id)
    return None


def _weakly(pipe: Any) -> Any:
    try:
        return weakref.ref(pipe)
    except TypeError:  # an object that cannot be referred to weakly is simply loaded again
        return None


def _give_back() -> None:
    gc.collect()
    if "torch" in sys.modules:
        cpu_fallback.release_cached_memory()
    return_free_heap()


def _memory_mb() -> tuple[int, int]:
    """``(card memory torch holds, resident memory of the process)`` in MB; 0 for a card never used."""
    import psutil

    card, torch = 0, sys.modules.get("torch")
    try:
        if torch is not None and torch.cuda.is_initialized():
            card = int(torch.cuda.memory_reserved()) // 2**20
    except Exception as exc:  # a broken driver must not stop the release
        logger.debug("Cannot read the card's memory: %s", type(exc).__name__)
    return card, int(psutil.Process().memory_info().rss) // 2**20


def _report(model_id: str, idle: float, before: tuple[int, int]) -> None:
    after = _memory_mb()
    ref = _released.get(model_id)
    logger.info(
        "Released speech model %s after %.0f s unused: %d MB of card memory and %d MB of process memory freed%s",
        model_id,
        idle,
        before[0] - after[0],
        before[1] - after[1],
        "; a caller still holds it" if ref is not None and ref() is not None else "",
    )


def _arm(delay: float) -> None:
    """Start the one timer unless it runs; the caller holds the lock. Every model waits the same time."""
    global _timer  # noqa: PLW0603
    if _timer is not None or IDLE_SECONDS <= 0:
        return
    timer = threading.Timer(delay, _on_timer)
    timer.daemon = True  # it never keeps the process from ending
    try:
        timer.start()
    except RuntimeError as exc:  # no more threads: the next use tries again
        logger.warning("Cannot time the release of speech models: %s", exc)
        return
    _timer = timer


def _on_timer() -> None:
    global _timer  # noqa: PLW0603
    try:
        release_idle()
    except Exception:
        logger.exception("Releasing idle speech models failed")
    finally:
        with _lock:
            _timer = None
            _arm_for_next()


def _arm_for_next() -> None:
    """Arm for the model that is due first; not at all when none is loaded. The caller holds the lock."""
    now = time.monotonic()
    waits = [
        IDLE_SECONDS if _busy.get(model_id) else _used_at.setdefault(model_id, now) + IDLE_SECONDS - now
        for model_id in list(_held())
    ]
    if waits:
        _arm(max(min(waits), _SOONEST_SECONDS))


def _reset_after_fork() -> None:
    """A forked worker has neither the parent's timer thread nor the threads that were using a model."""
    global _lock, _timer  # noqa: PLW0603
    _lock, _timer = threading.Lock(), None
    _busy.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)
