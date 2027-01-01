# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One round trip for many items, and one atomic step for read-then-write (#24525)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from testkit.fake_redis_pipeline import FakeAsyncPipeline

from . import state_persistence
from .rl_router_test import _KEY, _make_router


@pytest.mark.asyncio
async def test_orphaned_tasks_are_removed_in_one_pipeline():
    redis = MagicMock(hgetall=AsyncMock(return_value={"a": "1", "b": "1", "keep": "1"}))
    pipe = FakeAsyncPipeline(MagicMock(hdel=AsyncMock(return_value=2)))
    redis.pipeline.return_value = pipe

    with patch.object(state_persistence, "get_async_redis_client", AsyncMock(return_value=redis)):
        removed = await state_persistence.cleanup_orphaned_task_state("dep", {"keep"})

    assert removed == 2
    assert [len(batch) for batch in pipe.executed] == [3]
    assert all(command[2:] == ("a", "b") for command in pipe.executed[0])


@pytest.mark.asyncio
async def test_two_decays_at_once_both_count():
    store = {}
    router = await _make_router(store)
    real_get = router._redis.get

    async def _slow_get(key):
        value = await real_get(key)
        await asyncio.sleep(0)  # let the other decay read the same value
        return value

    router._redis.get = _slow_get

    await asyncio.gather(router._decay_epsilon(), router._decay_epsilon())

    assert store[_KEY("rl:router:step_count")] == b"2"
