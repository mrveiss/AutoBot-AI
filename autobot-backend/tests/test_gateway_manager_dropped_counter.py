# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the dropped-messages counter on the gateway message queue (#17287)."""

import pytest

from services.gateway.message_queue import MessageQueue


def _dropped_count(namespace: str, reason: str) -> float:
    """Read the dropped-messages counter sample from the process-wide registry (#17287)."""
    from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

    labels = {"namespace": namespace, "reason": reason}
    registry = get_metrics_manager().registry
    return registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0


@pytest.mark.asyncio
async def test_queue_full_increments_dropped_counter():
    """A forced queue-full drop increments the dropped-messages counter (#17287)."""
    queue = MessageQueue(max_queue_size=1)
    before = _dropped_count("gateway", "queue_full")

    await queue.enqueue({"platform": "web"})
    await queue.enqueue({"platform": "web"})

    assert _dropped_count("gateway", "queue_full") == before + 1


@pytest.mark.asyncio
async def test_queue_full_drop_survives_metrics_failure(monkeypatch):
    """A failing metrics manager must not turn a queue-full drop into a crash (#17287)."""
    import autobot_shared.monitoring.prometheus_metrics as prom
    from autobot_shared.monitoring.metrics.websocket import record_message_dropped

    def _boom():
        raise RuntimeError("metrics unavailable")

    monkeypatch.setattr(prom, "get_metrics_manager", _boom)
    assert record_message_dropped("gateway", "queue_full") is None

    queue = MessageQueue(max_queue_size=1)
    await queue.enqueue({"platform": "web"})
    await queue.enqueue({"platform": "web"})  # queue full: drop path completes without raising
    assert queue.queue.qsize() == 1
