# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Dropped-messages counter for non-connected live-event clients and failed LLC publishes (#17287)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.websockets import WebSocketState

from live_event_manager import LiveEventManager


def _dropped_count(namespace: str, reason: str) -> float:
    """Read the dropped-messages counter sample from the process-wide registry (#17287)."""
    from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

    labels = {"namespace": namespace, "reason": reason}
    registry = get_metrics_manager().registry
    return registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0


@pytest.mark.asyncio
async def test_non_connected_client_counts_a_drop_and_is_reported_disconnected():
    """A subscribed socket that is no longer CONNECTED loses the message with a counted drop (#17287)."""
    ws = MagicMock()
    ws.client_state = WebSocketState.CONNECTED  # subscribe() refuses a socket that is already closed
    ws.send_json = AsyncMock()
    before = _dropped_count("live_events", "client_not_connected")

    manager = LiveEventManager()
    await manager.subscribe(ws, "global")
    ws.client_state = WebSocketState.DISCONNECTED  # then the client goes away while still subscribed
    sent, disconnected = await manager._send_to_clients({ws}, {"type": "live_event"})

    assert (sent, disconnected) == (0, [ws])
    ws.send_json.assert_not_awaited()
    await manager.remove_client(ws)
    assert _dropped_count("live_events", "client_not_connected") == before + 1


@pytest.mark.asyncio
async def test_connected_client_successful_send_is_not_counted():
    """A successful send never touches the dropped counter (#17287)."""
    ws = MagicMock()
    ws.client_state = WebSocketState.CONNECTED
    ws.send_json = AsyncMock()
    before = _dropped_count("live_events", "client_not_connected")

    manager = LiveEventManager()
    await manager.subscribe(ws, "global")
    sent, disconnected = await manager._send_to_clients({ws}, {"type": "live_event"})
    await manager.remove_client(ws)

    assert (sent, disconnected) == (1, [])
    assert _dropped_count("live_events", "client_not_connected") == before


@pytest.mark.asyncio
async def test_watchdog_notify_publish_failure_counts_a_drop_and_stays_best_effort():
    """A publish that raises after Redis was obtained is counted, and _notify still returns (#17287)."""
    from llc.scheduler.budget_watchdog import BudgetWatchdog

    redis = MagicMock()
    redis.publish = AsyncMock(side_effect=ConnectionError("redis went away"))
    before = _dropped_count("llc", "notification_publish_failed")

    with patch("llc.scheduler.budget_watchdog.get_async_redis_client", AsyncMock(return_value=redis)):
        result = await BudgetWatchdog()._notify("c1", "budget.company_hard_stop", {"company_id": "c1"})

    assert result is None
    assert _dropped_count("llc", "notification_publish_failed") == before + 1
