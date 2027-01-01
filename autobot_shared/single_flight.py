# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Keyed single flight: concurrent misses of one key share ONE rebuild (#22597).

The one home of the pattern. Prefer one :class:`SingleFlight` per owner object over a module-level one, so
the slots die with their owner. It holds no results: a finished task leaves its slot, and caching the value
is the caller's job.

* A cancelled caller stops waiting; the rebuild goes on for the others. Waiting is ``asyncio.wait``, which never
  cancels its task. Not ``asyncio.shield``: from Python 3.14 it logs a task's failure as "exception in shielded
  future" once any shielded caller was cancelled, whoever else receives it.
* Every waiter gets the task's result or exception. The exception is always retrieved; when nobody is waiting
  any more, its type name (never its text) is logged.
* Every unfinished task is strongly held, also after :meth:`SingleFlight.forget`, so it cannot be collected
  mid-run.
* :meth:`SingleFlight.forget` makes later callers start fresh (after a write); current waiters are not touched.
* :meth:`SingleFlight.drain` waits until nothing runs (before a close), the forgotten tasks too. A shutdown gives
  it :data:`SHUTDOWN_SETUP_WAIT_SECONDS`, so a set-up that hangs does not keep the process from stopping.
* A close uses :meth:`SingleFlight.abandon`: it waits like ``drain``, and a task that outlasts the wait is joined by
  nobody and learns from :meth:`SingleFlight.abandoned` to release what it holds and publish nothing.
* A task that is finished, or belongs to another event loop (tests, Celery), is replaced, never awaited.
* Threads: an instance is meant for one event loop at a time. Loops on several threads never share a task and
  never raise from the bookkeeping, but they take the slot from each other, which costs extra rebuilds.
* Context: the task runs in a copy of the FIRST caller's ``contextvars`` context. A factory must not depend
  on a context value that differs between callers of one key; put such a value in the key or pass it in.
  The same goes for request-bound objects (a DB session): the task can outlive the caller that started it.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable, Coroutine, Hashable
from typing import Any, Generic, TypeVar

from autobot_shared.env_utils import env_float_clamped

logger = logging.getLogger(__name__)

# How long one shutdown step waits for a set-up still under way. The unit's stop timeout is shared by every step.
SHUTDOWN_SETUP_WAIT_SECONDS = env_float_clamped("AUTOBOT_SHUTDOWN_SETUP_WAIT_SECONDS", 3.0, positive_finite=True)

K = TypeVar("K", bound=Hashable)
T = TypeVar("T")


class SingleFlight(Generic[K, T]):
    """At most one task in flight per key, shared by everyone who asks while it runs."""

    def __init__(self) -> None:
        self._tasks: dict[K, asyncio.Task[T]] = {}
        self._waiters: dict[asyncio.Task[T], int] = {}  # every unfinished task -> callers waiting on it
        self._abandoned: set[asyncio.Task[T]] = set()  # unfinished tasks that a close stopped waiting for

    async def run(self, key: K, factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Await the task in flight for *key*, starting ``factory()`` when there is none."""
        task = self.start(key, factory)
        await self.wait(task)
        return task.result()

    def start(self, key: K, factory: Callable[[], Coroutine[Any, Any, T]]) -> asyncio.Task[T]:
        """The live task for *key*, or a new one running ``factory()``. Await it only through :meth:`wait`."""
        task = self.live(key)
        if task is None:
            self._drop_closed_loops()
            task = self._tasks[key] = asyncio.get_running_loop().create_task(factory())
            self._waiters[task] = 0
            task.add_done_callback(functools.partial(self._retire, key))
        return task

    async def wait(self, task: asyncio.Task[T], timeout: float | None = None) -> bool:
        """Wait up to *timeout* for a task from :meth:`start`; True when it finished. Never cancels it."""
        if task in self._waiters:
            self._waiters[task] += 1
        try:
            done, _ = await asyncio.wait((task,), timeout=timeout)
        finally:
            if task in self._waiters:
                self._waiters[task] -= 1
        return bool(done)

    def current(self, key: K) -> asyncio.Task[T] | None:
        """The task in *key*'s slot. A factory compares it with its own task to learn it was forgotten."""
        return self._tasks.get(key)

    def live(self, key: K) -> asyncio.Task[T] | None:
        """The task a caller on this loop would join, or None."""
        task = self._tasks.get(key)
        if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
            return None
        return task

    def unfinished(self) -> list[asyncio.Task[T]]:
        """Every task of this loop still running, the forgotten ones too."""
        loop = asyncio.get_running_loop()
        return [task for task in self._waiters if not task.done() and task.get_loop() is loop]

    async def drain(self, timeout: float | None = None, what: str | None = None) -> bool:
        """Wait until nothing runs, what started meanwhile included. Cancels nothing and counts as no waiter.

        True when nothing runs: with nothing running it returns without yielding, so the caller may close or clear
        right after it. False when *timeout* seconds passed first, after a warning naming *what* (or the tasks).
        """
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while tasks := self.unfinished():
            left = None if deadline is None else deadline - loop.time()
            if left is not None and left <= 0:
                names = what or self._names(tasks)
                logger.warning("Stopped waiting after %ss for a set-up still under way: %s", timeout, names)
                return False
            await asyncio.wait(tasks, timeout=left)
        return True

    def _names(self, tasks: list[asyncio.Task[T]]) -> str:
        """The key of each task, or the name of its coroutine once it was forgotten."""
        keys = {task: str(key) for key, task in self._tasks.items()}
        return ", ".join(
            sorted(keys.get(t) or str(getattr(t.get_coro(), "__qualname__", "shared task")) for t in tasks)
        )

    def forget(self, key: K) -> None:
        """Empty *key*'s slot: later callers start a new task. The old one still finishes for its waiters."""
        self._tasks.pop(key, None)

    async def abandon(self, timeout: float, what: str) -> None:
        """For a close: :meth:`drain`, then give up what still runs. Its factory has to ask :meth:`abandoned`."""
        if not await self.drain(timeout, what):
            self._abandoned.update(self.unfinished())
            self._tasks.clear()

    def abandoned(self) -> bool:
        """Asked by a factory about itself, before it publishes: did a close stop waiting for it?"""
        return asyncio.current_task() in self._abandoned

    def _drop_closed_loops(self) -> None:
        """Release tasks whose loop closed before they finished: their done-callback never runs."""
        left = [task for task in list(self._waiters) if task.get_loop().is_closed()]
        for task in left:
            self._waiters.pop(task, None)
        for key, task in list(self._tasks.items()):
            if task in left:
                self._tasks.pop(key, None)

    def _retire(self, key: K, task: asyncio.Task[T]) -> None:
        if self._tasks.get(key) is task:  # a newer task's slot is not ours to clear
            self._tasks.pop(key, None)
        waiting = self._waiters.pop(task, 0)
        self._abandoned.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None and not waiting:
            name = getattr(task.get_coro(), "__qualname__", "shared task")
            logger.warning("%s failed with no caller waiting: %s", name, type(error).__name__)


__all__ = ["SHUTDOWN_SETUP_WAIT_SECONDS", "SingleFlight"]
