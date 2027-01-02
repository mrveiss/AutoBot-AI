# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tokenizing and inference off the event loop: one call per model, a limited number in all (#24371).

Why one call per model, although ``InferenceSession.run`` is thread safe in ONNX Runtime: the DirectML provider
does not allow two calls of ``run`` on one session, and a Hugging Face fast tokenizer sets its truncation and
padding on the shared object at every call. Calls for different models run side by side.

This module ships inside the standalone Windows package: PyInstaller's
``installer/npu_worker.spec`` analyses ``app/npu_worker.py`` with
``pathex=[app]``, and ``scripts/install.ps1`` copies only this tree. Nothing
here may import ``autobot_shared`` — it is not on the worker's disk.
"""

import asyncio
import weakref
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

STOPPING = "The worker is shutting down; the model call was not run"


class WorkerStopping(RuntimeError):
    """The shutdown kept a model call from running."""


def _free(lock: asyncio.Lock, done: asyncio.Future) -> None:
    """The thread has ended: the model is free again."""
    lock.release()
    if not done.cancelled():
        done.exception()  # read here too, for a caller that was cancelled and never will


class InferenceThreads:
    """The threads that run model calls, and the lock of each model."""

    def __init__(self, limit: int) -> None:
        self._executor = ThreadPoolExecutor(max_workers=limit, thread_name_prefix="npu-inference")
        # Weak: a name sent by a caller keeps no lock once nobody holds or awaits it
        self._model_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._closing = False
        #: Model calls whose thread has ended; it stands still while the worker hangs.
        self.finished = 0

    def _ended(self, lock: asyncio.Lock, done: asyncio.Future) -> None:
        self.finished += 1
        _free(lock, done)

    async def run(self, model_name: str, work: Callable[..., Any], *args: Any) -> Any:
        """``work(*args)`` in a thread, once no other call for this model runs.

        The lock is given back by the thread's end, not by the caller's: a cancelled request leaves its thread
        running, and the model stays taken until that thread is done. A call that the shutdown kept from running
        raises :class:`WorkerStopping`.
        """
        lock = self._model_locks.setdefault(model_name, asyncio.Lock())
        await lock.acquire()
        try:
            if self._closing:
                raise WorkerStopping(STOPPING)
            future = asyncio.get_running_loop().run_in_executor(self._executor, work, *args)
        except BaseException:
            lock.release()
            raise
        future.add_done_callback(lambda done: self._ended(lock, done))
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            if not future.cancelled():  # the caller was cancelled, not the queued call
                raise
            raise WorkerStopping(STOPPING) from None

    async def close(self) -> None:
        """Wait for the calls that run; the ones still queued are dropped."""
        self._closing = True
        await asyncio.to_thread(self._executor.shutdown, wait=True, cancel_futures=True)
