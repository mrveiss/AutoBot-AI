# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Background work that a run does not wait for, kept in order per key (#24500, #24508)."""

import asyncio
from functools import partial
from typing import Coroutine

from autobot_shared.async_compat import fire_and_forget


class OrderedBackgroundTasks:
    """Each key's coroutines run one after another, in the order they were submitted."""

    def __init__(self) -> None:
        self._tails: dict[str, asyncio.Task] = {}  # the newest task still running, per key

    def submit(self, key: str, work: Coroutine, name: str) -> None:
        """Run *work* after what was submitted for *key* before it. Never blocks the caller."""
        task = fire_and_forget(self._after(self._tails.get(key), work), name=name)
        self._tails[key] = task
        task.add_done_callback(partial(self._forget, key))

    async def drain(self) -> None:
        """Wait until everything submitted has run."""
        while self._tails:
            await asyncio.wait(list(self._tails.values()))

    def _forget(self, key: str, task: asyncio.Task) -> None:
        if self._tails.get(key) is task:
            del self._tails[key]

    @staticmethod
    async def _after(previous: asyncio.Task | None, work: Coroutine) -> None:
        if previous is not None and not previous.done():
            await asyncio.wait({previous})
        await work
