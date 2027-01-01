# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An async view of the trigger tests' dict-backed Redis stand-in."""

from unittest.mock import AsyncMock, MagicMock

from redis.exceptions import WatchError

from testkit.fake_redis_pipeline import FakeAsyncPipeline


def async_trigger_store(sync: MagicMock) -> MagicMock:
    """*sync*, a dict-backed stand-in, behind the ``redis.asyncio`` calls the service makes (#24525)."""
    mock = MagicMock()
    for name in ("get", "setex", "delete", "sadd", "srem", "smembers"):
        setattr(mock, name, AsyncMock(side_effect=getattr(sync, name).side_effect))
    mock.mget = AsyncMock(side_effect=lambda keys: [sync.get(key) for key in keys])

    async def _transaction(func, *watches):
        async with FakeAsyncPipeline(mock, detect_watch_conflicts=True) as pipe:
            while True:
                try:
                    await pipe.watch(*watches)
                    await func(pipe)
                    return await pipe.execute()
                except WatchError:
                    continue

    mock.transaction = _transaction
    return mock
