# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.advanced_control`` system routes and WebSockets (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch96AdvancedControlSystemAndWebSocketFINAL`` and the
emergency-stop assertions of ``TestBatch95AdvancedControlTakeoverManagement``: the system status is graded from the
metrics it reports, the health route reflects the real streaming state, the emergency stop answers with the service's
report, a failing collaborator is a fixed 500 envelope that never carries its cause, and both WebSockets refuse before
the handshake, hand an admitted client to the right handler and end without an error when the peer leaves.

Not asserted here: ``GET /system/health`` when a collaborator fails. That REST path answers a valid ``{"status":
"unhealthy"}`` body (the model's count fields default to ``None``, "unknown"), and it is pinned through TestClient in
``advanced_control_failures_test.py`` (``test_system_health_failure_answers_a_valid_unhealthy_body``, #22957). The
WebSocket, which calls the handler directly, streams that same body and is covered below. The two WebSocket handlers'
own unexpected-error path is also not asserted.
"""

from __future__ import annotations

import threading
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.websockets import WebSocketDisconnect

from api import advanced_control as control_api
from tests._advanced_control_behaviour_doubles import BASE, EMERGENCY, control_client, install_advanced_control_doubles
from tests._behaviour_app import LEAK, assert_error_envelope

_error = partial(assert_error_envelope, prefix="ADVANCED_CONTROL")
_POLICY_VIOLATION = 1008
_WAIT_S = 5
_OK = {"status": "ok", "critical_alerts": [], "warnings": []}
_BOOT = 1000.0


@pytest.fixture
def ns(monkeypatch):
    doubles = install_advanced_control_doubles(monkeypatch)
    monkeypatch.setattr("psutil.cpu_percent", lambda: 11.0)
    monkeypatch.setattr("psutil.virtual_memory", lambda: SimpleNamespace(percent=22.0))
    monkeypatch.setattr("psutil.disk_usage", lambda path: SimpleNamespace(percent=33.0))
    monkeypatch.setattr("psutil.pids", lambda: [1, 2, 3])
    monkeypatch.setattr("psutil.getloadavg", lambda: (0.5, 0.5, 0.5), raising=False)
    monkeypatch.setattr("psutil.boot_time", lambda: _BOOT)
    doubles.grade = Mock(return_value=dict(_OK))
    monkeypatch.setattr(control_api, "evaluate_resource_thresholds", doubles.grade)
    return doubles


@pytest.fixture
def client(ns):
    return control_client()


def test_the_system_status_reports_the_metrics_it_graded_and_a_duration_for_uptime(client, ns) -> None:
    response = client.get(f"{BASE}/system/status")

    body = response.json()
    status = body["system_status"]
    assert response.status_code == 200
    assert (status["status"], status["resource_alerts"]) == ("healthy", [])
    assert status["uptime_seconds"] == pytest.approx(status["timestamp"] - _BOOT)
    assert status["streaming_capabilities"] == {"vnc": True, "max_sessions": 4, "novnc_available": True}
    assert body["resource_usage"] == {
        "cpu_percent": 11.0,
        "memory_percent": 22.0,
        "disk_usage": 33.0,
        "process_count": 3,
        "load_average": [0.5, 0.5, 0.5],
    }
    assert body["active_sessions"] == [{"session_id": "stream-1"}]
    assert (len(body["pending_takeovers"]), len(body["active_takeovers"])) == (1, 2)
    ns.grade.assert_called_once_with({"cpu_percent": 11.0, "memory_percent": 22.0, "disk_percent": 33.0})


@pytest.mark.parametrize(
    ("verdict", "vnc", "expected"),
    [
        ("ok", True, "healthy"),
        ("warning", True, "degraded"),
        ("critical", True, "unhealthy"),
        ("ok", False, "degraded"),
        ("critical", False, "unhealthy"),
    ],
)
def test_the_system_status_is_derived_from_the_resource_verdict_and_streaming_availability(
    client, ns, verdict, vnc, expected
) -> None:
    ns.grade.return_value = {"status": verdict, "critical_alerts": ["c"], "warnings": ["w"]}
    ns.desktop.vnc_manager.vnc_available = vnc

    status = client.get(f"{BASE}/system/status").json()["system_status"]

    assert (status["status"], status["resource_alerts"]) == (expected, ["c", "w"])


def test_a_failing_system_status_is_a_fixed_500_envelope_that_never_leaks(client, ns) -> None:
    ns.takeover.get_pending_requests.side_effect = KeyError(LEAK)

    response = client.get(f"{BASE}/system/status")

    assert _error(response, 500, "server_error", "get_system_status") == {"operation": "get_system_status"}


def test_the_emergency_stop_answers_with_the_services_report(client, ns) -> None:
    response = client.post(f"{BASE}/system/emergency-stop")

    assert (response.status_code, response.json()) == (200, EMERGENCY)
    ns.emergency.assert_awaited_once_with()


def test_a_failing_emergency_stop_is_a_fixed_500_envelope_that_never_leaks(client, ns) -> None:
    ns.emergency.side_effect = KeyError(LEAK)

    response = client.post(f"{BASE}/system/emergency-stop")

    assert _error(response, 500, "server_error", "emergency_system_stop") == {"operation": "emergency_system_stop"}


@pytest.mark.parametrize("route", ["/system/status", "/system/health", "/system/emergency-stop"])
def test_a_non_admin_is_refused_before_a_system_route_runs(ns, route) -> None:
    method = "post" if route.endswith("stop") else "get"

    response = getattr(control_client(admin=False), method)(f"{BASE}{route}")

    assert (response.status_code, response.json()["detail"]) == (403, "Admin access required")
    assert not ns.emergency.called


@pytest.mark.parametrize(("vnc", "status"), [(True, "healthy"), (False, "degraded")])
def test_the_health_reflects_the_real_streaming_and_takeover_state(client, ns, vnc, status) -> None:
    ns.desktop.vnc_manager.vnc_available = vnc

    response = client.get(f"{BASE}/system/health")

    assert (response.status_code, response.json()) == (
        200,
        {
            "status": status,
            "desktop_streaming_available": vnc,
            "novnc_available": True,
            "active_streaming_sessions": 1,
            "pending_takeovers": 1,
            "active_takeovers": 2,
            "paused_tasks": 3,
        },
    )


# --- WebSockets -------------------------------------------------------------------------------------------------


def _refuse_with_policy_close(result):
    """A guard double that closes the socket before the handshake (as the real guards do) and returns *result*."""

    async def guard(websocket):
        await websocket.close(code=_POLICY_VIOLATION)
        return result

    return guard


@pytest.fixture
def ws(ns, monkeypatch):
    """Admit every guard; the monitoring loop's pause ends the stream as a peer disconnect after one frame."""
    ns.paused = threading.Event()

    async def sleep(delay):
        ns.paused.set()
        raise WebSocketDisconnect()

    monkeypatch.setattr(control_api, "enforce_ws_origin", AsyncMock(return_value=True))
    monkeypatch.setattr(control_api, "enforce_ws_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(control_api, "enforce_ws_desktop_auth", AsyncMock(return_value={"username": "alice"}))
    monkeypatch.setattr(control_api, "asyncio", SimpleNamespace(sleep=sleep))
    return ns


@pytest.mark.parametrize("guard", ["enforce_ws_origin", "enforce_ws_admin"])
def test_the_monitoring_socket_is_closed_before_the_handshake_when_a_guard_refuses(ws, monkeypatch, client, guard):
    monkeypatch.setattr(control_api, guard, _refuse_with_policy_close(False))

    with pytest.raises(WebSocketDisconnect) as closed, client.websocket_connect(f"{BASE}/ws/monitoring"):
        pass

    assert closed.value.code == _POLICY_VIOLATION
    assert not ws.takeover.get_pending_requests.called


def test_the_monitoring_socket_streams_the_health_then_ends_cleanly_when_the_peer_leaves(ws, client) -> None:
    with client.websocket_connect(f"{BASE}/ws/monitoring") as socket:
        frame = socket.receive_json()
        assert ws.paused.wait(_WAIT_S)
        with pytest.raises(WebSocketDisconnect):
            socket.receive_json()

    assert frame["type"] == "system_health"
    assert (frame["data"]["status"], frame["data"]["active_takeovers"]) == ("healthy", 2)


def test_a_failing_health_is_streamed_as_the_unhealthy_frame_without_its_cause(ws, client) -> None:
    ws.takeover.get_pending_requests.side_effect = KeyError(LEAK)

    with client.websocket_connect(f"{BASE}/ws/monitoring") as socket:
        frame = socket.receive_json()

    # The frame is the REST body (AdvancedControlHealthResponse): status only, every count unknown, no error text (#22957).
    assert frame == {"type": "system_health", "data": {"status": "unhealthy"}}


def test_a_failure_while_streaming_sends_a_fixed_error_frame_and_closes(ws, client, monkeypatch) -> None:
    monkeypatch.setattr(control_api, "get_system_health", AsyncMock(side_effect=KeyError(LEAK)))

    with client.websocket_connect(f"{BASE}/ws/monitoring") as socket:
        frame = socket.receive_json()
        with pytest.raises(WebSocketDisconnect):
            socket.receive_json()

    assert frame == {"type": "error", "message": "Operation failed"}


@pytest.mark.parametrize("guard", ["enforce_ws_origin", "enforce_ws_desktop_auth"])
def test_the_desktop_socket_is_closed_before_the_handshake_when_a_guard_refuses(ws, monkeypatch, client, guard):
    monkeypatch.setattr(control_api, guard, _refuse_with_policy_close(None if "auth" in guard else False))

    with pytest.raises(WebSocketDisconnect) as closed, client.websocket_connect(f"{BASE}/ws/desktop/stream-1"):
        pass

    assert closed.value.code == _POLICY_VIOLATION
    assert not ws.desktop.handle_websocket_client.called


def _serve(ws, *, then=None) -> threading.Event:
    """Make the streaming manager's handler send one frame (then run *then*) and record its arguments."""
    served = threading.Event()

    async def handle(websocket, path):
        await websocket.send_json({"path": path})
        served.set()
        if then is not None:
            raise then

    ws.desktop.handle_websocket_client.side_effect = handle
    return served


def test_an_admitted_desktop_client_is_handed_to_the_streaming_manager_with_its_session_path(ws, client) -> None:
    served = _serve(ws)

    with client.websocket_connect(f"{BASE}/ws/desktop/stream-7") as socket:
        assert socket.receive_json() == {"path": "/ws/desktop/stream-7"}
        assert served.wait(_WAIT_S)

    (call,) = ws.desktop.handle_websocket_client.await_args_list
    assert call.args[1] == "/ws/desktop/stream-7"


def test_a_desktop_peer_that_leaves_ends_the_handler_without_an_error(ws, client) -> None:
    served = _serve(ws, then=WebSocketDisconnect())

    with client.websocket_connect(f"{BASE}/ws/desktop/stream-7") as socket:  # exiting re-raises an app error
        assert socket.receive_json() == {"path": "/ws/desktop/stream-7"}
        assert served.wait(_WAIT_S)
