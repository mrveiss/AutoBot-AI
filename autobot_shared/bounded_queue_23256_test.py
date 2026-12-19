# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Full-queue policy per event class on the bounded hot-path queues (#23256)."""

import asyncio

import pytest

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.eventually import eventually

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


@pytest.mark.asyncio
async def test_content_is_never_evicted_by_progress():
    queue, before = _queue(2), _dropped()
    await queue.put("token-1")
    await queue.put("token-2")

    assert queue.put_droppable("progress") is False

    assert [queue.get_nowait(), queue.get_nowait()] == ["token-1", "token-2"]
    assert _dropped() == before + 1


@pytest.mark.asyncio
async def test_progress_eviction_skips_content_and_drops_only_the_oldest_progress():
    queue = _queue(3)
    queue.put_droppable("p1")
    await queue.put("token")
    queue.put_droppable("p2")
    queue.put_droppable("p3")

    assert [queue.get_nowait() for _ in range(3)] == ["token", "p2", "p3"]


@pytest.mark.asyncio
async def test_token_queue_blocks_the_producer_rather_than_dropping():
    queue, before = _queue(1), _dropped()
    await queue.put("t1")

    blocked = asyncio.create_task(queue.put("t2"))
    await eventually(lambda: queue.waiting_putters, watch=blocked)  # the producer is parked waiting for room
    assert not blocked.done(), "the producer must wait for room, not drop the token"
    assert await queue.get() == "t1"
    await asyncio.wait_for(blocked, 1)

    assert await queue.get() == "t2"
    assert _dropped() == before


@pytest.mark.asyncio
async def test_overbound_admits_a_sentinel_into_a_full_queue_and_wakes_the_consumer():
    queue = _queue(1)
    await queue.put("t1")
    queue.put_overbound(None)

    assert queue.qsize() == 2
    assert [await queue.get(), await queue.get()] == ["t1", None]


def test_put_droppable_after_overbound_items_never_raises_and_stays_correct():
    queue, before = _queue(2), _dropped()
    queue.put_droppable("p1")
    for n in range(3):
        queue.put_overbound(f"c{n}")  # 4 items in a bound of 2
    assert queue.qsize() == 4

    assert queue.put_droppable("p2") is False, "no droppable left to evict: the arrival is dropped"

    assert [queue.get_nowait() for _ in range(queue.qsize())] == ["c0", "c1", "c2"]
    assert _dropped() == before + 2, "one eviction (p1) and one dropped arrival (p2)"


def test_put_droppable_over_bound_evicts_until_there_is_room():
    queue = _queue(2)
    for n in range(3):
        queue.put_droppable(f"p{n}")
    queue.put_overbound("c")

    assert queue.put_droppable("p-new") is True, "both queued droppables are evicted to make room"
    assert [queue.get_nowait(), queue.get_nowait()] == ["c", "p-new"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["put", "droppable", "overbound"])
async def test_a_waiting_getter_is_woken_by_each_kind_of_put(kind):
    queue = _queue(2)
    getter = asyncio.create_task(queue.get())
    await asyncio.sleep(0)
    assert not getter.done()

    if kind == "put":
        await queue.put("x")
    elif kind == "droppable":
        queue.put_droppable("x")
    else:
        queue.put_overbound("x")

    assert await asyncio.wait_for(getter, 1) == "x"


@pytest.mark.asyncio
async def test_a_blocked_putter_is_woken_when_a_get_makes_room_below_the_bound():
    queue = _queue(1)
    await queue.put("a")
    queue.put_overbound("b")  # 2 items, bound 1
    blocked = asyncio.create_task(queue.put("c"))
    await eventually(lambda: queue.waiting_putters, watch=blocked)  # the producer is parked waiting for room
    parked = queue._putters[0]  # the one capture of the parked future, to prove a wake below

    queue.get_nowait()  # 1 item, still at the bound: no wake
    assert not parked.done() and queue.waiting_putters == 1
    queue.get_nowait()  # 0 items: below the bound, the parked putter is woken
    assert parked.done()
    queue.put_overbound("d")  # refill before the woken putter runs, so it re-checks and parks afresh
    await eventually(lambda: queue.waiting_putters, watch=blocked)
    assert not blocked.done(), "the woken putter re-checked the bound and parked again"
    assert queue.get_nowait() == "d"
    await asyncio.wait_for(blocked, 1)
    assert queue.get_nowait() == "c"


@pytest.mark.asyncio
async def test_waiting_putters_counts_only_parked_putters():
    queue = _queue(1)
    assert queue.waiting_putters == 0
    await queue.put("a")
    blocked = asyncio.create_task(queue.put("b"))
    await eventually(lambda: queue.waiting_putters == 1, watch=blocked)
    queue.get_nowait()
    await asyncio.wait_for(blocked, 1)
    assert queue.waiting_putters == 0

    cancelled = asyncio.create_task(queue.put("c"))
    await eventually(lambda: queue.waiting_putters == 1, watch=cancelled)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert queue.waiting_putters == 0


@pytest.mark.asyncio
async def test_a_cancelled_getter_does_not_swallow_the_wakeup():
    queue = _queue(2)
    first = asyncio.create_task(queue.get())
    second = asyncio.create_task(queue.get())
    await asyncio.sleep(0)

    queue.put_overbound("x")
    first.cancel()

    assert await asyncio.wait_for(second, 1) == "x"


def test_put_nowait_raises_queue_full_at_the_bound():
    queue = _queue(1)
    queue.put_nowait("a")

    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait("b")


@pytest.mark.asyncio
async def test_put_terminal_admits_into_a_full_queue_wakes_the_consumer_and_writes_no_warning(caplog):
    queue = _queue(1)
    await queue.put("t1")
    with caplog.at_level("WARNING"):
        queue.put_terminal(None)
    assert queue.qsize() == 2 and not caplog.records
    assert [await queue.get(), await queue.get()] == ["t1", None]


def test_a_repeating_terminal_producer_warns_once_per_episode_past_the_small_allowance(caplog):
    from autobot_shared.bounded_queue import TERMINAL_OVERBOUND_WARN_AFTER

    queue = _queue(1)
    queue.put_nowait("a")
    with caplog.at_level("WARNING"):
        for _ in range(TERMINAL_OVERBOUND_WARN_AFTER):
            queue.put_terminal(None)
        assert not caplog.records  # a producer inside the allowance stays silent
        for _ in range(3):
            queue.put_terminal(None)
    assert len(caplog.records) == 1  # one warning for the episode, however many more arrive


def test_contrast_put_overbound_into_a_full_queue_still_warns(caplog):
    queue = _queue(1)
    queue.put_nowait("a")
    with caplog.at_level("WARNING"):
        queue.put_overbound("b")
    assert len(caplog.records) == 1


def test_overbound_warning_is_rearmed_when_the_queue_drops_below_the_bound(caplog):
    queue = _queue(1)
    queue.put_nowait("a")
    with caplog.at_level("WARNING"):
        queue.put_overbound("b")
        queue.put_overbound("c")  # same episode: no second warning
        assert len(caplog.records) == 1
        for _ in range(3):
            queue.get_nowait()  # back below the bound
        queue.put_nowait("d")
        queue.put_overbound("e")  # new episode
    assert len(caplog.records) == 2


@pytest.mark.asyncio
async def test_put_nowait_wakes_a_waiting_getter():
    queue = _queue(2)
    getter = asyncio.ensure_future(queue.get())
    await asyncio.sleep(0)
    assert not getter.done()

    queue.put_nowait("x")

    assert await asyncio.wait_for(getter, 0.5) == "x"


def test_overbound_warning_is_rearmed_when_a_droppable_eviction_brings_it_below_the_bound(caplog):
    queue = _queue(3)
    queue.put_droppable("p1")
    queue.put_droppable("p2")
    queue.put_nowait("c1")
    with caplog.at_level("WARNING"):
        queue.put_overbound("c2")  # 4 items in a bound of 3: episode 1
        assert len(caplog.records) == 1
        queue.put_droppable("p3")  # evicts p1 and p2 (len 2, below the bound) before admitting p3
        assert queue.qsize() == 3
        queue.put_overbound("c3")  # full again: a new episode warns again
    assert len(caplog.records) == 2
