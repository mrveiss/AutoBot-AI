# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.monitoring`` realtime WebSocket (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch109MonitoringCOMPLETE``: an unauthenticated socket is
closed and never registered, a client command is answered, a bad frame is ignored, and every way a session ends
unregisters the connection. The authentication handshake, the connection manager and the collector are doubles
patched at the names ``api/monitoring.py`` uses.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.websockets import WebSocketDisconnect

from api import monitoring as monitoring_api
from testkit.behaviour_app_test import LEAK, behaviour_client, build_app

_WS = "/api/monitoring/realtime"
_POLICY_VIOLATION = 1008


@pytest.fixture
def sock(monkeypatch) -> SimpleNamespace:
    """The doubles behind the endpoint; the handshake accepts unless ``refuse`` is set."""
    state = SimpleNamespace(
        refuse=False,
        manager=SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(), update_interval=2.0),
        collect=AsyncMock(return_value={"cpu": 4}),
    )

    async def handshake(websocket):
        if state.refuse:
            await websocket.close(code=_POLICY_VIOLATION)
            return None
        await websocket.accept()
        return {"username": "alice"}

    monkeypatch.setattr(monitoring_api, "open_authenticated_ws", handshake)
    monkeypatch.setattr(monitoring_api, "ws_manager", state.manager)
    monkeypatch.setattr(monitoring_api, "collect_metrics", state.collect)
    return state


@pytest.fixture
def client(sock):
    return behaviour_client(build_app(monitoring_api.router, "/api/monitoring"))


def test_a_socket_that_fails_the_handshake_is_closed_and_never_registered(client, sock) -> None:
    sock.refuse = True

    with pytest.raises(WebSocketDisconnect) as closed, client.websocket_connect(_WS):
        pass

    assert closed.value.code == _POLICY_VIOLATION
    sock.manager.connect.assert_not_awaited()


def test_a_get_current_metrics_command_is_answered_with_the_collected_metrics(client, sock) -> None:
    with client.websocket_connect(_WS) as ws:
        ws.send_text(json.dumps({"type": "get_current_metrics"}))
        reply = json.loads(ws.receive_text())

    assert reply == {"type": "metrics_response", "data": {"cpu": 4}}
    sock.manager.connect.assert_awaited_once()


def test_a_valid_update_interval_is_applied_and_acknowledged(client, sock) -> None:
    with client.websocket_connect(_WS) as ws:
        ws.send_text(json.dumps({"type": "update_interval", "interval": 5.0}))
        reply = json.loads(ws.receive_text())

    assert reply == {"type": "interval_updated", "interval": 5.0}
    assert sock.manager.update_interval == 5.0


_IGNORED = ["not json", json.dumps({"type": "nope"}), json.dumps({"type": "update_interval", "interval": 99})]


@pytest.mark.parametrize("frame", _IGNORED)
def test_a_bad_frame_or_an_out_of_range_interval_is_ignored_and_the_session_goes_on(client, sock, frame) -> None:
    with client.websocket_connect(_WS) as ws:
        ws.send_text(frame)
        ws.send_text(json.dumps({"type": "get_current_metrics"}))
        reply = json.loads(ws.receive_text())

    assert reply["type"] == "metrics_response"
    assert sock.manager.update_interval == 2.0


def test_a_client_that_hangs_up_is_unregistered(client, sock) -> None:
    with client.websocket_connect(_WS):
        pass

    sock.manager.disconnect.assert_awaited_once()


def test_a_failing_collector_ends_the_session_and_unregisters_without_leaking(client, sock) -> None:
    sock.collect.side_effect = RuntimeError(LEAK)

    # The handler returns without a close frame, so a receive would block forever. Wait instead for the
    # unregister it does on its way out; leaving the session first could cancel it before the frame is read.
    unregistered = threading.Event()
    sock.manager.disconnect.side_effect = lambda _ws: unregistered.set()
    with client.websocket_connect(_WS) as ws:
        ws.send_text(json.dumps({"type": "get_current_metrics"}))
        assert unregistered.wait(timeout=5)

    sock.collect.assert_awaited_once()
    sock.manager.disconnect.assert_awaited_once()
