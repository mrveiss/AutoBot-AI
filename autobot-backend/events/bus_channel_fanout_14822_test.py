# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
EventBus routing after the socket consolidation (#14816, #14822).

Two properties are load-bearing for the frontend's move onto a single socket:

* An event for in-process listeners must also reach WebSocket clients, or the
  frontend on ``/ws/live`` would silently miss workflow, chain-of-thought and
  approval events.
* ``PersistStrategy.REDIS`` must publish rather than drop.  It previously logged
  critical and returned.
"""

from unittest.mock import AsyncMock, patch

import pytest

from events.bus import EventBus, PersistStrategy


@pytest.fixture
def buses():
    """Patch both managers and yield (event_manager, live_event_manager)."""
    event_manager = AsyncMock()
    live_manager = AsyncMock()
    with (
        patch("events.bus.get_event_manager", return_value=event_manager),
        patch("events.bus.get_live_event_manager", return_value=live_manager),
    ):
        yield event_manager, live_manager


@pytest.mark.asyncio
async def test_both_reaches_the_channel_so_the_single_socket_still_sees_it(buses):
    """#14822: without this the frontend loses every event published for in-process listeners."""
    event_manager, live_manager = buses

    await EventBus().publish("global", "workflow_step_started", {"step": 1}, persist=PersistStrategy.BOTH)

    live_manager.publish.assert_awaited_once()
    assert live_manager.publish.await_args.args[0] == "global"
    # In-process listeners must keep working too.
    event_manager.publish.assert_awaited_once()


@pytest.mark.asyncio
async def test_memory_does_not_notify_in_process_listeners(buses):
    event_manager, live_manager = buses

    await EventBus().publish("task:1", "progress", {}, persist=PersistStrategy.MEMORY)

    live_manager.publish.assert_awaited_once()
    event_manager.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_redis_publishes_durably_instead_of_dropping(buses):
    """#14816: this path used to log critical and return."""
    _event_manager, live_manager = buses

    await EventBus().publish("chat:c1", "chat.message_added", {"m": 1}, persist=PersistStrategy.REDIS)

    live_manager.publish.assert_awaited_once()
    assert (
        live_manager.publish.await_args.kwargs.get("durable") is True
    ), "REDIS published without requesting durable storage — nothing to replay from"


@pytest.mark.asyncio
async def test_every_strategy_reaches_a_different_set_of_backends(buses):
    """#14894: two members did the same thing. A member that repeats another one's reach fails here."""
    event_manager, live_manager = buses
    reach = {}
    for strategy in PersistStrategy:
        event_manager.publish.reset_mock()
        live_manager.publish.reset_mock()
        await EventBus().publish("global", "evt", {}, persist=strategy)
        durable = bool(live_manager.publish.await_args.kwargs.get("durable"))
        reach[strategy] = (event_manager.publish.await_count, live_manager.publish.await_count, durable)
    assert reach == {
        PersistStrategy.MEMORY: (0, 1, False),
        PersistStrategy.BOTH: (1, 1, False),
        PersistStrategy.REDIS: (0, 1, True),
    }
    assert len(set(reach.values())) == len(PersistStrategy.__members__), "a second name for one strategy"
