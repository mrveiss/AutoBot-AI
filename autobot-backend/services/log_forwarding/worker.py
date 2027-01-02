# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The bounded queue of one destination and the task that empties it (#24415).

Each destination has its own, so one that is down holds up no other and keeps at most ``QUEUE_SIZE`` lines.
"""

from __future__ import annotations

import asyncio
from typing import List, Optional

from autobot_shared.logging_manager import get_logger
from services.log_forwarding.base import LogDestination
from services.log_forwarding.destination_config import level_rank
from services.log_forwarding.entry import ForwardedEntry

logger = get_logger(__name__)

_POLL_S = 0.2  # how soon a waiting worker notices that it is being stopped


class DestinationWorker:
    """Batches the lines of one destination and sends them, with its retries."""

    def __init__(self, destination: LogDestination, queue_size: int):
        self.destination = destination
        self.dropped = 0
        self._sending = 0
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=queue_size)
        self._stopping = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    def offer(self, entry: ForwardedEntry) -> None:
        """Queue ``entry`` if the destination wants its level; a full queue drops it and counts."""
        if level_rank(entry.level) < level_rank(self.destination.config.min_level):
            return
        try:
            self.queue.put_nowait(entry)
        except asyncio.QueueFull:
            self.dropped += 1
            self.destination.record_failed(1)
            if self.dropped % self.queue.maxsize == 1:
                logger.warning("Log queue of %s is full, %d lines dropped", self.destination.config.name, self.dropped)

    async def _take(self, timeout: float) -> Optional[ForwardedEntry]:
        try:
            return await asyncio.wait_for(self.queue.get(), max(0.0, min(timeout, _POLL_S)))
        except TimeoutError:
            return None

    async def _next_batch(self) -> List[ForwardedEntry]:
        first = await self._take(_POLL_S)
        if first is None:
            return []
        batch = [first]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.destination.config.batch_timeout
        while len(batch) < self.destination.config.batch_size:
            if not self.queue.empty():
                batch.append(self.queue.get_nowait())
                continue
            remaining = deadline - loop.time()
            if remaining <= 0 or self._stopping.is_set():
                break
            if (entry := await self._take(remaining)) is not None:
                batch.append(entry)
        return batch

    async def _deliver(self, batch: List[ForwardedEntry]) -> None:
        config = self.destination.config
        self._sending = len(batch)
        attempts = 1 if self._stopping.is_set() else 1 + config.retry_count
        for attempt in range(attempts):
            if await self.destination.send(batch):
                self._sending = 0
                return
            if attempt + 1 == attempts or self._stopping.is_set():
                break
            try:
                await asyncio.wait_for(self._stopping.wait(), config.retry_delay)
            except TimeoutError:
                pass
        self._sending = 0
        self.destination.record_failed(len(batch))

    async def _run(self) -> None:
        while not (self._stopping.is_set() and self.queue.empty()):
            if batch := await self._next_batch():
                await self._deliver(batch)

    async def stop(self, timeout: float) -> None:
        """Send what is queued, one attempt each; give up after ``timeout`` seconds."""
        self._stopping.set()
        done, _ = await asyncio.wait({self._task}, timeout=timeout)
        if not done:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            lost = self.queue.qsize() + self._sending
            self.destination.record_failed(lost)
            logger.warning("Log forwarding gave up %d lines for %s at stop", lost, self.destination.config.name)
