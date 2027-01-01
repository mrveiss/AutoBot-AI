# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Redis task queue connects the async client; it awaited a synchronous one before (#24525)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from testkit.fake_redis_pipeline import FakeAsyncPipeline
from utils.task_queue import RedisTaskQueue


def _redis() -> MagicMock:
    redis = MagicMock()
    for name in ("hset", "zadd", "hget"):
        setattr(redis, name, AsyncMock(return_value=None))
    redis.zscore = AsyncMock(side_effect=lambda key, _task_id: 1.0 if key.endswith(":running") else None)
    return redis


@pytest.mark.asyncio
async def test_a_queue_without_an_injected_client_uses_the_async_one():
    redis = _redis()
    with patch("utils.task_queue.get_async_redis_client", return_value=redis):
        queue = RedisTaskQueue()
        task_id = await queue.enqueue("job")

    assert task_id
    redis.hset.assert_awaited_once()
    redis.zadd.assert_awaited_once()


@pytest.mark.asyncio
async def test_status_and_result_reads_are_awaited():
    redis = _redis()
    queue = RedisTaskQueue(redis_client=redis)

    assert (await queue.get_task_status("t1")).value == "running"
    assert await queue.get_task_result("t1") is None
    redis.hget.assert_awaited_once()


@pytest.mark.asyncio
async def test_queue_stats_count_all_queues_in_one_pipeline():
    redis = _redis()
    pipe = FakeAsyncPipeline(MagicMock(zcard=AsyncMock(return_value=2)))
    redis.pipeline = MagicMock(return_value=pipe)

    stats = await RedisTaskQueue(redis_client=redis).get_queue_stats()

    assert stats["total_tasks"] == 8
    assert len(pipe.executed) == 1 and len(pipe.executed[0]) == 5
