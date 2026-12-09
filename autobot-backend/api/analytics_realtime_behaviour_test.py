# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.analytics`` WebSocket endpoints (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch108AnalyticsCOMPLETE``: a refused handshake closes the
socket and registers nothing, a client command is answered, a bad frame is answered or ignored, a failing collector
never puts its cause on the wire, and every way a session ends unregisters the connection. The doubles are the ones
the HTTP tests use (``testkit/analytics_behaviour_doubles.py``).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.websockets import WebSocketDisconnect

from api import analytics as analytics_api
from testkit.analytics_behaviour_doubles import POLICY_VIOLATION, install_analytics_doubles
from testkit.behaviour_app_test import LEAK, behaviour_client, build_app

_BASE = "/api/analytics"
_REALTIME = f"{_BASE}/ws/realtime"
_LIVE = f"{_BASE}/ws/analytics/live"


@pytest.fixture
def ana(monkeypatch) -> SimpleNamespace:
    return install_analytics_doubles(monkeypatch)


@pytest.fixture
def client(ana):
    overrides = {analytics_api.get_current_user: lambda: {"username": "alice"}}
    return behaviour_client(build_app(analytics_api.router, _BASE, overrides))


def _frames(ws, count: int) -> list[dict]:
    return [json.loads(ws.receive_text()) for _ in range(count)]


def test_a_refused_handshake_closes_the_socket_and_registers_nothing(client, ana) -> None:
    ana.handshake = False

    for path in (_REALTIME, _LIVE):
        with pytest.raises(WebSocketDisconnect) as closed, client.websocket_connect(path):
            pass
        assert closed.value.code == POLICY_VIOLATION
    assert not ana.state["websocket_connections"]


def test_realtime_confirms_the_connection_and_registers_the_socket(client, ana) -> None:
    with client.websocket_connect(_REALTIME) as ws:
        (hello,) = _frames(ws, 1)
        registered = len(ana.state["websocket_connections"])

    assert hello["type"] == "connected"
    assert registered == 1


def test_realtime_answers_a_subscribe_and_a_get_current_command(client, ana) -> None:
    with client.websocket_connect(_REALTIME) as ws:
        _frames(ws, 1)
        ws.send_text(json.dumps({"type": "subscribe", "metrics": ["cpu"]}))
        ws.send_text(json.dumps({"type": "get_current"}))
        subscribed, current = _frames(ws, 2)

    assert (subscribed["type"], subscribed["subscribed_to"]) == ("subscription_confirmed", ["cpu"])
    assert current["type"] == "current_snapshot"
    assert current["data"]["performance_snapshot"] == {"cpu_percent": 10, "memory_percent": 20, "disk_percent": 30}


def test_realtime_answers_bad_json_with_an_error_frame_and_ignores_an_unknown_command(client, ana) -> None:
    with client.websocket_connect(_REALTIME) as ws:
        _frames(ws, 1)
        ws.send_text("not json")
        ws.send_text(json.dumps({"type": "nope"}))
        ws.send_text(json.dumps({"type": "subscribe"}))
        bad, after = _frames(ws, 2)

    assert (bad["type"], bad["message"]) == ("error", "Invalid JSON in client message")
    assert (after["type"], after["subscribed_to"]) == ("subscription_confirmed", "all")


def test_realtime_with_a_failing_collector_sends_an_error_frame_without_the_cause_and_goes_on(client, ana) -> None:
    ana.collector.collect_all_metrics.side_effect = RuntimeError(LEAK)

    with client.websocket_connect(_REALTIME) as ws:
        _frames(ws, 1)
        ws.send_text(json.dumps({"type": "get_current"}))
        failed = ws.receive_text()
        ws.send_text(json.dumps({"type": "subscribe"}))
        after = json.loads(ws.receive_text())

    assert json.loads(failed)["type"] == "error"
    assert LEAK not in failed
    assert after["type"] == "subscription_confirmed"


@pytest.mark.parametrize("path", [_REALTIME, _LIVE])
def test_a_client_that_hangs_up_is_unregistered(client, ana, path) -> None:
    with client.websocket_connect(path) as ws:
        ws.receive_text()

    assert ana.state["websocket_connections"].left.wait(timeout=5)
    assert not ana.state["websocket_connections"]


# ------------------------------------------------------------------ WS /ws/analytics/live


def test_live_confirms_its_channels_then_sends_the_first_round_of_updates_in_order(client, ana) -> None:
    with client.websocket_connect(_LIVE) as ws:
        hello, performance, activity, health = _frames(ws, 4)

    assert hello["type"] == "connection_established"
    assert hello["channels"] == ["performance", "api_activity", "system_health", "alerts"]
    assert (performance["type"], performance["data"]["cpu_percent"]) == ("performance_update", 20)
    assert activity["data"] == {"recent_calls_count": 0, "recent_calls": [], "total_api_calls": 3}
    assert (health["type"], health["data"]["alerts_count"]) == ("system_health", 0)


def test_live_answers_a_snapshot_request(client, ana) -> None:
    with client.websocket_connect(_LIVE) as ws:
        _frames(ws, 4)
        ws.send_text(json.dumps({"type": "request_snapshot"}))
        (snapshot,) = _frames(ws, 1)

    assert snapshot["type"] == "snapshot_response"
    assert snapshot["data"]["system_metrics"]["cpu"]["value"] == 7


def test_live_skips_a_failing_performance_update_and_never_sends_the_cause(client, ana) -> None:
    ana.ctl.collect_performance_metrics.side_effect = RuntimeError(LEAK)

    with client.websocket_connect(_LIVE) as ws:
        raw = [ws.receive_text() for _ in range(3)]

    assert [json.loads(m)["type"] for m in raw] == ["connection_established", "api_activity", "system_health"]
    assert LEAK not in "".join(raw)


def test_live_with_a_failing_snapshot_sends_an_error_frame_without_the_cause(client, ana) -> None:
    with client.websocket_connect(_LIVE) as ws:
        _frames(ws, 4)
        ana.collector.collect_all_metrics.side_effect = RuntimeError(LEAK)
        ws.send_text(json.dumps({"type": "request_snapshot"}))
        failed = ws.receive_text()

    assert json.loads(failed)["type"] == "error"
    assert LEAK not in failed


def test_a_loop_failure_sends_a_fixed_error_frame_never_the_cause(client, ana, monkeypatch) -> None:
    # The shared error frame of both sockets' loops (``_send_error_safely``) carries a fixed message (#22947).
    failing = AsyncMock(side_effect=RuntimeError(LEAK))
    monkeypatch.setattr(analytics_api, "_handle_realtime_client_command", failing)

    with client.websocket_connect(_REALTIME) as ws:
        _frames(ws, 1)
        ws.send_text("{}")
        failed = ws.receive_text()

    assert json.loads(failed)["type"] == "error" and json.loads(failed)["message"] == "Analytics error"
    assert LEAK not in failed
