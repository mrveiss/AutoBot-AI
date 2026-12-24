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
* Every waiter gets the task's result or exception. The exception is also retrieved by the helper, so
  asyncio never logs "exception was never retrieved" when every caller was cancelled.
* :meth:`SingleFlight.forget` makes later callers start fresh (after a write); current waiters are not touched.
* A task that is finished, or belongs to another event loop (tests, Celery), is replaced, never awaited.
* Context: the task runs in a copy of the FIRST caller's ``contextvars`` context. A factory must not depend
  on a context value that differs between callers of one key; put such a value in the key or pass it in.
  The same goes for request-bound objects (a DB session): the task can outlive the caller that started it.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Coroutine, Hashable
from typing import Any, Generic, TypeVar

K = TypeVar("K", bound=Hashable)
T = TypeVar("T")


class SingleFlight(Generic[K, T]):
    """At most one task in flight per key, shared by everyone who asks while it runs."""

    def __init__(self) -> None:
        self._tasks: dict[K, asyncio.Task[T]] = {}

    async def run(self, key: K, factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Await the task in flight for *key*, starting ``factory()`` when there is none."""
        loop = asyncio.get_running_loop()
        task = self._tasks.get(key)
        if task is None or task.done() or task.get_loop() is not loop:
            task = self._tasks[key] = loop.create_task(factory())
            task.add_done_callback(functools.partial(self._retire, key))
        await asyncio.wait((task,))  # cancelling this caller leaves the task running
        return task.result()

    def current(self, key: K) -> asyncio.Task[T] | None:
        """The task in *key*'s slot. A factory compares it with its own task to learn it was forgotten."""
        return self._tasks.get(key)

    def forget(self, key: K) -> None:
        """Empty *key*'s slot: later callers start a new task. The old one still finishes for its waiters."""
        self._tasks.pop(key, None)

    def _retire(self, key: K, task: asyncio.Task[T]) -> None:
        if self._tasks.get(key) is task:  # a newer task's slot is not ours to clear
            del self._tasks[key]
        if not task.cancelled():
            task.exception()


__all__ = ["SingleFlight"]
