# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Progress snapshots with a lifetime are listed under their type and can be removed (#17268)."""

from unittest.mock import MagicMock

import fakeredis.aioredis
import pytest

import task_execution_tracker
from testkit.redis_standin import hand_out

KIND = "knowledge_vectorization"


@pytest.fixture
def store(monkeypatch):
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    hand_out(monkeypatch, client, task_execution_tracker)
    return client


def _tracker():
    return task_execution_tracker.TaskExecutionTracker(memory_manager=MagicMock())


async def _listed(tracker) -> list:
    return [snapshot["operation_id"] for snapshot in await tracker.list_progress(KIND)]


@pytest.mark.asyncio
async def test_a_snapshot_with_a_lifetime_expires_and_is_listed_under_its_type(store):
    tracker = _tracker()

    assert await tracker.update_progress("a", 10, operation_type=KIND, ttl_seconds=60) is True
    await tracker.update_progress("b", 20, operation_type="other", ttl_seconds=60)
    await tracker.update_progress("c", 30, operation_type=KIND)

    assert await _listed(tracker) == ["a"]
    assert 0 < await store.ttl("operation:a:progress") <= 60
    assert await store.ttl("operation:c:progress") == -1


@pytest.mark.asyncio
async def test_a_snapshot_that_is_gone_is_not_listed(store):
    tracker = _tracker()
    await tracker.update_progress("a", 10, operation_type=KIND, ttl_seconds=60)

    await store.delete("operation:a:progress")

    assert await _listed(tracker) == []


@pytest.mark.asyncio
async def test_a_deleted_snapshot_leaves_the_store_and_the_list(store):
    tracker = _tracker()
    await tracker.update_progress("a", 10, operation_type=KIND, ttl_seconds=60)

    assert await tracker.delete_progress("a") is True
    assert await tracker.delete_progress("a") is False
    assert await store.zcard(f"operations:index:{KIND}") == 0


@pytest.mark.asyncio
async def test_without_a_store_a_write_answers_false_and_a_read_raises(monkeypatch):
    hand_out(monkeypatch, None, task_execution_tracker)
    tracker = _tracker()

    assert await tracker.update_progress("a", 10) is False
    assert await tracker.get_progress("a") is None
    with pytest.raises(ConnectionError):
        await tracker.list_progress(KIND)
