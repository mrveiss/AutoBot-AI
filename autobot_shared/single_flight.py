# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Single-flight: concurrent callers for one key await ONE run of an expensive coroutine (#20402)."""

import asyncio
from typing import Any, Awaitable, Callable, Dict


class SingleFlight:
    """Share one in-flight run per key; callers with a different key stay independent."""

    def __init__(self) -> None:
        self._inflight: Dict[str, "asyncio.Task[Any]"] = {}

    async def run(self, key: str, make_coro: Callable[[], Awaitable[Any]]) -> Any:
        """Await the run in flight for ``key``, starting ``make_coro()`` if there is none.

        Shielded, so one caller being cancelled never cancels the run the others await.
        """
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(make_coro())
            self._inflight[key] = task
            task.add_done_callback(lambda _t: self._inflight.pop(key, None))
        return await asyncio.shield(task)

    def __len__(self) -> int:
        return len(self._inflight)
