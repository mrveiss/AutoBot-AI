# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An in-memory Redis with just the pub/sub surface the turn-cancel bus uses (#18448).

``publish`` returns the number of subscribers it reached, exactly as Redis does:
the bus's "how many acks to wait for" depends on that number being real.
"""

from autobot_shared.testkit.fake_pubsub import QueuePubSub


class FakePubSub(QueuePubSub):
    def __init__(self, redis):
        super().__init__()
        self._redis = redis

    async def subscribe(self, channel):
        self._redis.subscribers.setdefault(channel, []).append(self.queue)
        await super().subscribe(channel)

    async def unsubscribe(self, channel):
        queues = self._redis.subscribers.get(channel, [])
        if self.queue in queues:
            queues.remove(self.queue)
        await super().unsubscribe(channel)

    async def aclose(self):
        for channel in list(self.channels):
            await self.unsubscribe(channel)


class FakeRedis:
    def __init__(self):
        self.subscribers = {}

    def pubsub(self):
        return FakePubSub(self)

    async def publish(self, channel, data):
        queues = self.subscribers.get(channel, [])
        for queue in queues:
            queue.put_nowait({"type": "message", "channel": channel, "data": data})
        return len(queues)

    def listeners(self, prefix):
        return sum(len(q) for ch, q in self.subscribers.items() if ch.startswith(prefix))
