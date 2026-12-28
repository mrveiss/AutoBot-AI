# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Doubles and the patching shared by the ``api.analytics`` behaviour tests (#22754).

One set of collaborator doubles for ``analytics_behaviour_test.py`` and ``analytics_realtime_behaviour_test.py``,
patched in at the names ``api/analytics.py`` uses, so neither file reaches a host metric, Redis or the network.
"""

from __future__ import annotations

import threading
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

from api import analytics as analytics_api

#: Close code of a refused handshake (policy violation).
POLICY_VIOLATION = 1008


class _Connections(set):
    """The registry of open sockets; ``left`` is set once a session unregisters itself."""

    def __init__(self) -> None:
        super().__init__()
        self.left = threading.Event()

    def discard(self, item) -> None:
        super().discard(item)
        self.left.set()


def _metric(value: float) -> SimpleNamespace:
    return SimpleNamespace(value=value, unit="%", category="system", metadata={"k": 1})


def _collector() -> SimpleNamespace:
    return SimpleNamespace(
        _is_collecting=False,
        _metrics_buffer=[1, 2],
        _retention_hours=24,
        collect_all_metrics=AsyncMock(return_value={"cpu": _metric(7)}),
        start_collection=AsyncMock(),
        stop_collection=AsyncMock(),
    )


def _controller(collector, redis) -> SimpleNamespace:
    return SimpleNamespace(
        metrics_collector=collector,
        communication_chains={"a": 1},
        api_frequencies={"x": 3},
        websocket_activity=defaultdict(int),
        collect_performance_metrics=AsyncMock(
            return_value={"system_performance": {"cpu_percent": 20, "memory_percent": 30}}
        ),
        analyze_communication_patterns=AsyncMock(return_value={"api_patterns": []}),
        get_usage_statistics=AsyncMock(return_value={"api_usage": {"calls": 1}}),
        detect_trends=AsyncMock(return_value={"cpu": "flat"}),
        code_tools_available=AsyncMock(return_value={"pylint": True}),
        get_redis_connection=AsyncMock(return_value=redis),
        track_api_call=AsyncMock(),
    )


def _hardware() -> SimpleNamespace:
    resources = {"cpu": {"usage_percent": 10}, "memory": {"usage_percent": 20}, "disk": {"usage_percent": 30}}
    return SimpleNamespace(
        get_system_health=AsyncMock(return_value={"status": "ok"}),
        get_system_resources=AsyncMock(return_value=resources),
    )


def _state() -> dict:
    return {
        "websocket_connections": _Connections(),
        "api_call_patterns": deque(),
        "performance_history": [],
        "code_analysis_cache": {},
        "last_analysis_time": None,
    }


def make_doubles() -> SimpleNamespace:
    """A double for each collaborator the endpoints reach, with the state dict they share."""
    redis = SimpleNamespace(ping=AsyncMock(), lpush=AsyncMock(), ltrim=AsyncMock(), lrange=AsyncMock(return_value=[]))
    collector = _collector()
    return SimpleNamespace(
        redis=redis,
        collector=collector,
        ctl=_controller(collector, redis),
        hw=_hardware(),
        state=_state(),
        handshake=True,
    )


def install_analytics_doubles(monkeypatch) -> SimpleNamespace:
    """Build the doubles and patch them in at the names ``api/analytics.py`` uses; return them."""
    doubles = make_doubles()

    async def open_ws(websocket):
        if not doubles.handshake:
            await websocket.close(code=POLICY_VIOLATION)
            return None
        await websocket.accept()
        return {"username": "alice"}

    for name, value in {
        "analytics_controller": doubles.ctl,
        "analytics_state": doubles.state,
        "local_hardware_monitor": doubles.hw,
        "open_authenticated_ws": open_ws,
        "try_frontend_url": lambda _cfg: None,
        "TimingConstants": SimpleNamespace(SHORT_DELAY=0.01),
        # Hermetic: the real config may reach Redis; no test asserts a host or a port.
        "config": SimpleNamespace(ollama_url=None),
    }.items():
        monkeypatch.setattr(analytics_api, name, value)
    return doubles
