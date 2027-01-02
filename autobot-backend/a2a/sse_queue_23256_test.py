# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A2A SSE and streamed-exec queues: bounded, with the policy per event class (#23256)."""

import asyncio
import json

import pytest

from a2a import sse_queue
from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.eventually import eventually
from autobot_shared.testkit.fake_pubsub import QueuePubSub
from intelligence.stream_queue import new_chunk_queue


def _msg(event: str, **extra) -> str:
    return json.dumps({"event": event, **extra})


@pytest.mark.asyncio
async def test_state_changes_drop_oldest_at_the_bound():
    queue = BoundedEventQueue(2)
    for n in range(3):
        await sse_queue.enqueue_pubsub_data(queue, _msg("state_change", state=str(n)), "t1")

    assert [json.loads(queue.get_nowait())["state"] for _ in range(2)] == ["1", "2"]


@pytest.mark.asyncio
async def test_artifact_blocks_the_reader_instead_of_dropping():
    queue = BoundedEventQueue(1)
    await sse_queue.enqueue_pubsub_data(queue, _msg("artifact_added", n=1), "t1")

    blocked = asyncio.create_task(sse_queue.enqueue_pubsub_data(queue, _msg("artifact_added", n=2), "t1"))
    await eventually(lambda: queue.waiting_putters, watch=blocked)  # the producer is parked waiting for room
    assert not blocked.done()
    queue.get_nowait()
    await asyncio.wait_for(blocked, 1)
    assert json.loads(queue.get_nowait())["n"] == 2


@pytest.mark.asyncio
async def test_terminal_event_ends_the_stream_even_when_the_queue_is_full():
    queue = BoundedEventQueue(1)
    await sse_queue.enqueue_pubsub_data(queue, _msg("artifact_added"), "t1")
    queue.get_nowait()

    assert await sse_queue.enqueue_pubsub_data(queue, _msg("state_change", terminal=True), "t1") is True
    assert queue.get_nowait() is not None
    assert queue.get_nowait() is None


@pytest.mark.asyncio
async def test_exec_chunk_queue_blocks_the_producer_and_never_drops():
    queue = new_chunk_queue()
    assert queue.maxsize >= 1
    queue = BoundedEventQueue(1)
    await queue.put("c1")

    blocked = asyncio.create_task(queue.put("c2"))
    await eventually(lambda: queue.waiting_putters, watch=blocked)  # the producer is parked waiting for room
    assert not blocked.done()
    queue.get_nowait()
    await asyncio.wait_for(blocked, 1)


@pytest.mark.asyncio
async def test_a_pubsub_failure_ends_the_stream_with_an_error_event_then_the_sentinel():
    from api.a2a import _pubsub_reader

    broken = QueuePubSub()
    await broken.subscribe("a2a:events:t1")
    broken.fail(ConnectionError("output buffer limit"))

    queue = BoundedEventQueue(1)
    await queue.put("pending")

    await _pubsub_reader(broken, queue, "t1")

    assert queue.get_nowait() == "pending"
    assert json.loads(queue.get_nowait()) == {"event": "error", "message": "Event stream interrupted"}
    assert queue.get_nowait() is None
