# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Full-queue policy per event class on the bounded hot-path queues (#23256)."""

import asyncio

import pytest

from autobot_shared.bounded_queue import BoundedEventQueue

_NS, _REASON = "queues", "test_bounded_queue_23256"


def _dropped() -> float:
    from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

    labels = {"namespace": _NS, "reason": _REASON}
    return get_metrics_manager().registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0


def _queue(maxsize: int) -> BoundedEventQueue:
    return BoundedEventQueue(maxsize, drop_namespace=_NS, drop_reason=_REASON)


def test_drop_oldest_at_a_full_progress_queue_keeps_the_newest_and_counts():
    queue, before = _queue(2), _dropped()
    for n in (1, 2, 3):
        queue.put_droppable(n)

    assert [queue.get_nowait(), queue.get_nowait()] == [2, 3]
    assert _dropped() == before + 1


def test_content_is_never_evicted_by_progress():
    queue, before = _queue(2), _dropped()
    queue.put_nowait("token-1")
    queue.put_nowait("token-2")

    assert queue.put_droppable("progress") is False

    assert [queue.get_nowait(), queue.get_nowait()] == ["token-1", "token-2"]
    assert _dropped() == before + 1


def test_progress_eviction_skips_content_and_drops_only_the_oldest_progress():
    queue = _queue(3)
    queue.put_droppable("p1")
    queue.put_nowait("token")
    queue.put_droppable("p2")
    queue.put_droppable("p3")

    assert [queue.get_nowait() for _ in range(3)] == ["token", "p2", "p3"]


@pytest.mark.asyncio
async def test_token_queue_blocks_the_producer_rather_than_dropping():
    queue, before = _queue(1), _dropped()
    await queue.put("t1")

    blocked = asyncio.create_task(queue.put("t2"))
    await asyncio.sleep(0.02)
    assert not blocked.done(), "the producer must wait for room, not drop the token"
    assert await queue.get() == "t1"
    await asyncio.wait_for(blocked, 1)

    assert await queue.get() == "t2"
    assert _dropped() == before


@pytest.mark.asyncio
async def test_overbound_admits_a_sentinel_into_a_full_queue_and_wakes_the_consumer():
    queue = _queue(1)
    queue.put_nowait("t1")
    queue.put_overbound(None)

    assert queue.qsize() == 2
    assert [await queue.get(), await queue.get()] == ["t1", None]
