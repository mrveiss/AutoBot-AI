# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stand-ins for a redis-py ``PubSub``, with what ``autobot_shared.redis_subscription`` uses of it.

Messages come from a queue. A wait blocks on it for the given time, as the client does, so a reader does not
spin. ``subscribe`` queues a confirmation, ``ping`` a "pong"; an exception in the queue is raised.
"""

import asyncio
import queue


def _message(kind, channel=None, data=None):
    return {"type": kind, "pattern": None, "channel": channel, "data": data}


class _Channels:
    """What is subscribed, and what a received item becomes."""

    def __init__(self):
        self.channels: list = []
        self.pings = 0

    @property
    def subscribed(self):
        return bool(self.channels)

    def _add(self, kind, channels):
        for channel in channels:
            self.channels.append(channel)
            self.queue.put_nowait(_message(kind, channel, len(self.channels)))

    def _remove(self, channels):
        self.channels = [c for c in self.channels if channels and c not in channels]

    def _pong(self):
        self.pings += 1
        self.queue.put_nowait(_message("pong", data=b""))

    def put(self, data, channel=None, kind="message"):
        """Queue one received message."""
        self.queue.put_nowait(_message(kind, channel, data))

    def fail(self, error):
        """The next wait raises *error*, as a lost connection does."""
        self.queue.put_nowait(error)

    @staticmethod
    def _received(item):
        if isinstance(item, BaseException):
            raise item
        return item


class QueuePubSub(_Channels):
    """The ``redis.asyncio`` PubSub."""

    def __init__(self):
        super().__init__()
        self.queue: asyncio.Queue = asyncio.Queue()

    async def subscribe(self, *channels):
        self._add("subscribe", channels)

    async def psubscribe(self, *patterns):
        self._add("psubscribe", patterns)

    async def unsubscribe(self, *channels):
        self._remove(channels)

    async def punsubscribe(self, *patterns):
        self._remove(patterns)

    async def get_message(self, ignore_subscribe_messages=False, timeout=0.0):
        try:
            async with asyncio.timeout(timeout):
                item = await self.queue.get()
        except TimeoutError:
            return None
        return self._received(item)

    async def ping(self, message=None):
        self._pong()

    async def aclose(self):
        self.channels = []

    async def close(self):
        await self.aclose()


class QueueSyncPubSub(_Channels):
    """The synchronous PubSub."""

    def __init__(self):
        super().__init__()
        self.queue: queue.Queue = queue.Queue()

    def subscribe(self, *channels):
        self._add("subscribe", channels)

    def unsubscribe(self, *channels):
        self._remove(channels)

    def get_message(self, ignore_subscribe_messages=False, timeout=0.0):
        try:
            item = self.queue.get(timeout=timeout)
        except queue.Empty:
            return None
        return self._received(item)

    def ping(self, message=None):
        self._pong()

    def close(self):
        self.channels = []
