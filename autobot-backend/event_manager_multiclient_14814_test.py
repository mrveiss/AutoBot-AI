# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Multi-client event delivery and delivery-independent persistence (#14814, #14822).

Clients are served by ``LiveEventManager``; ``EventManager`` persists each
``PersistStrategy.BOTH`` event and notifies the in-process listeners. These drive
the publish entry points and assert what each client received and what the
persistence hook recorded.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.websockets import WebSocketState

import events.bus as bus_module
from autobot_shared.eventually import eventually
from event_manager import EventManager
from live_event_manager import LiveEventManager


def _client(send_json=None):
    """A connected socket stand-in; ``received()`` is what reached its send."""
    ws = MagicMock()
    ws.client_state = WebSocketState.CONNECTED
    ws.send_json = send_json or AsyncMock()
    ws.close = AsyncMock()
    return ws


def _payloads(ws) -> list:
    return [call.args[0]["payload"] for call in ws.send_json.await_args_list]


@pytest.fixture
def live(monkeypatch):
    stream = MagicMock()
    stream.next_event_id = AsyncMock(side_effect=range(1, 1000))
    stream.append = AsyncMock()
    monkeypatch.setattr("live_event_manager.get_channel_event_stream", lambda: stream)
    return LiveEventManager()


@pytest.fixture
def events(monkeypatch, live):
    """The bus over fresh managers: ``events`` is the in-process one, ``live`` serves the clients."""
    manager = EventManager()
    monkeypatch.setattr(bus_module, "get_event_manager", lambda: manager)
    monkeypatch.setattr(bus_module, "get_live_event_manager", lambda: live)
    return manager


async def _publish(payload: dict, channel: str = "global") -> None:
    await bus_module.publish_event(channel, "progress", payload, persist=bus_module.PersistStrategy.BOTH)


@pytest.mark.asyncio
async def test_two_clients_both_receive_every_event(live, events):
    first, second = _client(), _client()
    for ws in (first, second):
        await live.subscribe(ws, "global")

    await _publish({"n": 1})
    await live.drain()

    assert _payloads(first) == [{"n": 1}]
    assert _payloads(second) == [{"n": 1}]
    await live.shutdown()


@pytest.mark.asyncio
async def test_one_client_disconnecting_does_not_silence_the_others(live, events):
    staying, leaving = _client(), _client()
    for ws in (staying, leaving):
        await live.subscribe(ws, "global")

    await live.remove_client(leaving)
    await _publish({"n": 2})
    await live.drain()

    assert _payloads(staying) == [{"n": 2}]
    assert _payloads(leaving) == []
    await live.shutdown()


@pytest.mark.asyncio
async def test_persistence_runs_with_zero_clients_connected(events):
    persisted = AsyncMock()
    events.register_persistence_hook(persisted)

    await _publish({"session_id": "s1"}, "chat:s1")

    persisted.assert_awaited_once()
    assert persisted.await_args.args[0]["payload"] == {"channel": "chat:s1", "session_id": "s1"}


@pytest.mark.asyncio
async def test_persistence_runs_exactly_once_regardless_of_client_count(live, events):
    persisted = AsyncMock()
    events.register_persistence_hook(persisted)
    for ws in (_client(), _client()):
        await live.subscribe(ws, "global")

    await _publish({"n": 3})

    persisted.assert_awaited_once()
    await live.shutdown()


@pytest.mark.asyncio
async def test_persistence_failure_does_not_stop_delivery(live, events):
    events.register_persistence_hook(AsyncMock(side_effect=RuntimeError("database unavailable")))
    ws = _client()
    await live.subscribe(ws, "global")

    await _publish({"n": 4})
    await live.drain()

    assert _payloads(ws) == [{"n": 4}]
    await live.shutdown()


@pytest.mark.asyncio
async def test_a_broken_client_is_dropped_and_counted_without_stopping_the_others(live, events):
    from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

    labels = {"namespace": "live_events", "reason": "client_send_failed"}
    registry = get_metrics_manager().registry
    before = registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0
    broken, healthy = _client(AsyncMock(side_effect=RuntimeError("socket closed"))), _client()
    for ws in (broken, healthy):
        await live.subscribe(ws, "global")

    await _publish({"n": 5})
    await eventually(lambda: broken.close.await_count == 1)
    await _publish({"n": 6})
    await live.drain()

    assert _payloads(healthy) == [{"n": 5}, {"n": 6}]
    assert broken.close.await_args.kwargs == {"code": 1013}  # retryable: the client reconnects
    assert broken.send_json.await_count == 1
    assert registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) == before + 1
    await live.shutdown()


@pytest.mark.asyncio
async def test_a_stalled_client_does_not_block_publish_or_the_others(live, events):
    async def never_returns(_message):
        await asyncio.Event().wait()

    stalled, healthy = _client(never_returns), _client()
    for ws in (stalled, healthy):
        await live.subscribe(ws, "global")

    await asyncio.wait_for(_publish({"n": 7}), 0.5)
    await eventually(lambda: healthy.send_json.await_count == 1)
    await live.remove_client(stalled)
    await live.shutdown()


@pytest.mark.asyncio
async def test_an_event_for_one_user_reaches_only_that_user(live, events):
    alice, bob = _client(), _client()
    await live.subscribe(alice, "agent:alice")
    await live.subscribe(bob, "agent:bob")
    await live.subscribe(bob, "global")

    await _publish({"text": "private"}, "agent:alice")
    await live.drain()

    assert _payloads(alice) == [{"text": "private"}]
    assert _payloads(bob) == []
    await live.shutdown()
