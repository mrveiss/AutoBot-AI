# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stalled live-event client cannot delay other clients or the publisher (#23255)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.websockets import WebSocketState

import events.client_sender as client_sender
from live_event_manager import LiveEventManager


def _dropped(reason: str) -> float:
    from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

    labels = {"namespace": "live_events", "reason": reason}
    return get_metrics_manager().registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0


def _ws(send_json=None):
    ws = MagicMock()
    ws.client_state = WebSocketState.CONNECTED
    ws.send_json = send_json or AsyncMock()
    ws.close = AsyncMock()
    return ws


async def _never_returns(_message):
    await asyncio.Event().wait()


async def _until(predicate, timeout=2.0):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout)


@pytest.fixture
def manager():
    mgr = LiveEventManager()
    stream = MagicMock()
    stream.next_event_id = AsyncMock(side_effect=range(1, 1000))
    stream.append = AsyncMock()
    mgr.stream = stream
    with patch("live_event_manager.get_channel_event_stream", return_value=stream):
        yield mgr


@pytest.mark.asyncio
async def test_never_reading_client_does_not_block_publish_or_other_clients(manager):
    stalled, healthy = _ws(_never_returns), _ws()
    for ws in (stalled, healthy):
        await manager.subscribe(ws, "global")

    sent = await asyncio.wait_for(manager.publish("global", "e", {"n": 1}), 0.5)

    assert sent == 2
    await _until(lambda: healthy.send_json.await_count == 1)
    await manager.shutdown()


@pytest.mark.asyncio
async def test_messages_arrive_in_publish_order_per_client(manager):
    ws = _ws()
    await manager.subscribe(ws, "global")
    for n in range(5):
        await manager.publish("global", "e", {"n": n})

    await _until(lambda: ws.send_json.await_count == 5)
    assert [c.args[0]["payload"]["n"] for c in ws.send_json.await_args_list] == [0, 1, 2, 3, 4]
    await manager.shutdown()


@pytest.mark.asyncio
async def test_queue_overflow_drops_and_closes_the_client_with_a_metric(manager):
    stalled, healthy = _ws(_never_returns), _ws()
    for ws in (stalled, healthy):
        await manager.subscribe(ws, "global")
    before = _dropped("client_queue_full")

    with patch.object(client_sender, "CLIENT_QUEUE_MAX", 1):
        manager._senders.clear()
        for ws in (stalled, healthy):
            manager._ensure_sender(ws)
        for n in range(3):
            await asyncio.wait_for(manager.publish("global", "e", {"n": n}), 0.5)
            await asyncio.sleep(0.01)

    await _until(lambda: stalled.close.await_count == 1)
    assert _dropped("client_queue_full") == before + 1
    assert id(stalled) not in manager._senders
    assert id(healthy) in manager._senders
    await manager.shutdown()


@pytest.mark.asyncio
async def test_send_timeout_drops_and_closes_the_client_with_a_metric(manager):
    stalled = _ws(_never_returns)
    await manager.subscribe(stalled, "global")
    before = _dropped("client_send_timeout")

    with (
        patch.object(client_sender, "CLIENT_SEND_TIMEOUT_S", 0.05),
        patch("live_event_manager.CLIENT_SEND_TIMEOUT_S", 0.05),
    ):
        await manager.publish("global", "e", {})
        await _until(lambda: stalled.close.await_count == 1)

    assert _dropped("client_send_timeout") == before + 1
    assert id(stalled) not in manager._senders


@pytest.mark.asyncio
async def test_remove_client_cancels_the_writer_task(manager):
    ws = _ws(_never_returns)
    await manager.subscribe(ws, "global")
    await manager.publish("global", "e", {})
    sender = manager._senders[id(ws)]
    task = sender._task

    await manager.remove_client(ws)

    assert task.done()
    assert sender.closed


@pytest.mark.asyncio
async def test_durable_publish_still_appends_to_the_replay_window(manager):
    ws = _ws()
    await manager.subscribe(ws, "task:t1")

    await manager.publish("task:t1", "e", {"k": "v"}, durable=True)

    await _until(lambda: ws.send_json.await_count == 1)
    stream = manager.stream
    stream.append.assert_awaited_once()
    assert ws.send_json.await_args.args[0]["event_id"] == stream.append.await_args.args[1]["event_id"]
    await manager.shutdown()
