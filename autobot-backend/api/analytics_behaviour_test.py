# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.analytics`` endpoints (#22754).

Replaces the ``inspect.getsource`` string assertions that ``TestBatch35`` and ``TestBatch41`` to ``TestBatch45``,
``TestBatch47`` (its ``initialize_analytics`` methods) and ``TestBatch108`` made about ``api.analytics``. The
contract judged here is what a caller sees: the success shapes, the refusal of bad input (422), the effect on the
collector and the connection registry, and the ``@with_error_handling`` envelope (``ANALYTICS`` prefix, category
``server_error``) when a collaborator raises, which never echoes the cause. The two WebSocket endpoints are judged in
``analytics_realtime_behaviour_test.py``.

The controller, its collector, the hardware monitor and Redis are doubles (``tests/_analytics_behaviour_doubles.py``)
patched at the names ``api/analytics.py`` uses; authentication is overridden, so no host metric or network is touched.
"""

from __future__ import annotations

import json
import ssl
from datetime import datetime, timedelta, timezone
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.routing import APIRoute

from api import analytics as analytics_api
from autobot_shared.api_routing.router_routes import effective_routes
from autobot_shared.redis_client import RedisDatabase
from autobot_shared.status_enums import Severity
from tests._analytics_behaviour_doubles import install_analytics_doubles
from tests._behaviour_app import LEAK, assert_error_envelope, behaviour_client, build_app

_BASE = "/api/analytics"
_error = partial(assert_error_envelope, prefix="ANALYTICS")  # error_code_prefix="ANALYTICS" on every handler covered
_EVENT = {"event_type": "noted", "timestamp": "t1", "data": {}}


class _Boom:
    """A collaborator whose every attribute read raises, to drive the boundary's 500 envelope."""

    def __getattr__(self, _name):
        raise RuntimeError(LEAK)


class _Peer:
    """A registered socket the track endpoint broadcasts to; ``alive=False`` makes its send fail."""

    def __init__(self, alive: bool = True) -> None:
        self.alive = alive
        self.sent: list = []

    async def send_json(self, payload) -> None:
        if not self.alive:
            raise RuntimeError(LEAK)
        self.sent.append(payload)


@pytest.fixture
def ana(monkeypatch) -> SimpleNamespace:
    """The doubles, patched in at the names ``api/analytics.py`` uses."""
    return install_analytics_doubles(monkeypatch)


@pytest.fixture
def client(ana):
    overrides = {analytics_api.get_current_user: lambda: {"username": "alice"}}
    return behaviour_client(build_app(analytics_api.router, _BASE, overrides))


def _fails(*path: str):
    """A breaker making the named double (``ctl`` or ``hw`` plus its method) raise when awaited."""

    def breaker(ana) -> None:
        owner = getattr(ana, path[0])
        for part in path[1:-1]:
            owner = getattr(owner, part)
        getattr(owner, path[-1]).side_effect = RuntimeError(LEAK)

    return breaker


def _collector_boom(ana) -> None:
    ana.ctl.metrics_collector = _Boom()


def _get(path: str):
    return lambda c: c.get(f"{_BASE}{path}")


def _post(path: str, **kwargs):
    return lambda c: c.post(f"{_BASE}{path}", **kwargs)


# (operation, call, what to break so the handler raises)
_ENDPOINTS = [
    ("get_dashboard_overview", _get("/dashboard/overview"), _fails("ctl", "code_tools_available")),
    ("get_detailed_system_health", _get("/system/health-detailed"), _fails("hw", "get_system_health")),
    ("get_performance_metrics", _get("/performance/metrics"), _fails("ctl", "collect_performance_metrics")),
    ("get_communication_patterns", _get("/communication/patterns"), _fails("ctl", "analyze_communication_patterns")),
    ("get_usage_statistics", _get("/usage/statistics"), _fails("ctl", "get_usage_statistics")),
    ("get_realtime_metrics", _get("/realtime/metrics"), _fails("collector", "collect_all_metrics")),
    ("track_analytics_event", _post("/events/track", json=_EVENT), _fails("ctl", "get_redis_connection")),
    ("get_historical_trends", _get("/trends/historical"), _fails("ctl", "detect_trends")),
    ("start_analytics_collection", _post("/collection/start"), _collector_boom),
    ("stop_analytics_collection", _post("/collection/stop"), _collector_boom),
    ("get_analytics_status", _get("/status"), _fails("ctl", "code_tools_available")),
]
# Routes this file does not judge: the dashboard task endpoints and root-cause lookup run Celery tasks.
_NOT_COVERED_HERE = {"analyze_root_cause", "start_dashboard_analysis", "get_dashboard_status"}


def test_every_http_route_is_judged_here_or_named_as_not_covered() -> None:
    routes = {
        m.route.endpoint.__name__
        for m in effective_routes(analytics_api.router)
        if isinstance(m.route, APIRoute) and m.route.endpoint.__module__ == analytics_api.__name__
    }

    assert routes - {e[0] for e in _ENDPOINTS} == _NOT_COVERED_HERE


@pytest.mark.parametrize(("operation", "call", "breaker"), _ENDPOINTS, ids=[e[0] for e in _ENDPOINTS])
def test_a_failing_collaborator_is_a_fixed_500_envelope_that_never_leaks(client, ana, operation, call, breaker):
    breaker(ana)

    response = call(client)

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


# ------------------------------------------------------------------ GET /dashboard/overview


def test_the_overview_gathers_every_block_and_names_the_code_analysis_status(client, ana) -> None:
    ana.ctl.get_usage_statistics.return_value = {"calls": 4}
    ana.state["code_analysis_cache"] = {"src": {}}

    body = client.get(f"{_BASE}/dashboard/overview").json()

    assert body["system_health"] == {"status": "ok"}
    assert body["usage_statistics"] == {"calls": 4}
    assert body["trends"] == {"cpu": "flat"}
    assert body["realtime_metrics"] == {"cpu": {"value": 7, "unit": "%", "category": "system"}}
    assert body["code_analysis_status"] == {
        "last_analysis": None,
        "cache_available": True,
        "cached_source_count": 1,
        "tools_available": {"pylint": True},
    }


def test_the_overview_reports_a_failed_block_in_place_and_keeps_the_others(client, ana) -> None:
    ana.hw.get_system_health.side_effect = RuntimeError(LEAK)

    response = client.get(f"{_BASE}/dashboard/overview")

    body = response.json()
    assert body["system_health"] == {"error": "unavailable"}  # a fixed marker, never str(exc) (#22947)
    assert body["trends"] == {"cpu": "flat"}
    assert LEAK not in response.text


# ------------------------------------------------------------------ GET /system/health-detailed


def test_detailed_health_reports_redis_per_database_and_no_alerts_when_resources_are_low(client, ana) -> None:
    body = client.get(f"{_BASE}/system/health-detailed").json()

    assert body["base_health"] == {"status": "ok"}
    assert body["analytics_health"]["redis_connectivity"] == {db.name: "connected" for db in RedisDatabase}
    assert body["analytics_health"]["websocket_connections"] == 0
    assert body["service_connectivity"] == {"redis": "checked_via_redis"}
    assert body["resource_alerts"] == []


def test_detailed_health_names_an_unreachable_or_failing_redis_without_the_cause(client, ana) -> None:
    ana.ctl.get_redis_connection.side_effect = RuntimeError(LEAK)

    body = client.get(f"{_BASE}/system/health-detailed")

    assert set(body.json()["analytics_health"]["redis_connectivity"].values()) == {"connection error"}
    assert LEAK not in body.text


def test_detailed_health_raises_cpu_and_memory_alerts_above_ninety_percent(client, ana) -> None:
    ana.hw.get_system_resources.return_value = {"cpu": {"usage_percent": 95}, "memory": {"usage_percent": 91.5}}

    alerts = client.get(f"{_BASE}/system/health-detailed").json()["resource_alerts"]

    warning = Severity.WARNING.value
    assert alerts == [
        {"type": "cpu_high", "message": "CPU usage at 95.0%", "severity": warning},
        {"type": "memory_high", "message": "Memory usage at 91.5%", "severity": warning},
    ]


def test_detailed_health_reports_each_configured_service(client, ana, monkeypatch) -> None:
    probe = AsyncMock(return_value=("ollama", {"status": "healthy", "status_code": 200}))
    monkeypatch.setattr(analytics_api, "_check_service", probe)
    monkeypatch.setattr(analytics_api, "config", SimpleNamespace(ollama_url="ollama-url"))

    body = client.get(f"{_BASE}/system/health-detailed").json()

    healthy = {"status": "healthy", "status_code": 200}
    assert body["service_connectivity"] == {"ollama": healthy, "redis": "checked_via_redis"}
    assert probe.await_args.args[1:] == ("ollama", "ollama-url")


def test_detailed_health_trusts_the_installations_own_ca_and_names_a_failure_by_type(client, ana, monkeypatch) -> None:
    """#23691: the frontend presents the installation's certificate, and every failure read "Internal server error"."""
    opened: list = []

    class _Client:
        def __init__(self, *, timeout: float, verify) -> None:
            self.verify = verify

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc) -> None: ...

        async def get(self, url: str):
            opened.append((url, self.verify))
            raise ConnectionRefusedError(LEAK)

    monkeypatch.setattr(analytics_api.httpx, "AsyncClient", _Client)
    monkeypatch.setattr(analytics_api, "assert_egress_policy", AsyncMock())
    monkeypatch.setattr(analytics_api, "get_internal_tls_context", lambda url, ca: ("verified by", ca))
    monkeypatch.setattr(analytics_api, "try_frontend_url", lambda _config: "https://served")
    fake = SimpleNamespace(ollama_url="http://ollama", misc=SimpleNamespace(tls_ca_path="own-ca"))
    monkeypatch.setattr(analytics_api, "config", fake)

    response = client.get(f"{_BASE}/system/health-detailed")

    assert dict(opened) == {"http://ollama/health": True, "https://served/health": ("verified by", "own-ca")}
    refused = {"status": "unreachable", "error": "ConnectionRefusedError"}
    assert response.json()["service_connectivity"] == {
        "ollama": refused,
        "frontend": refused,
        "redis": "checked_via_redis",
    }
    assert LEAK not in response.text


def test_detailed_health_reports_a_service_whose_ca_file_is_unusable(client, ana, monkeypatch) -> None:
    """The error comes before any request; the service was then missing from the answer."""
    monkeypatch.setattr(analytics_api, "get_internal_tls_context", MagicMock(side_effect=ssl.SSLError(LEAK)))
    monkeypatch.setattr(analytics_api, "try_frontend_url", lambda _config: "https://served")
    fake = SimpleNamespace(ollama_url=None, misc=SimpleNamespace(tls_ca_path="broken.pem"))
    monkeypatch.setattr(analytics_api, "config", fake)

    response = client.get(f"{_BASE}/system/health-detailed")

    assert response.json()["service_connectivity"]["frontend"] == {"status": "unreachable", "error": "SSLError"}
    assert LEAK not in response.text


# ------------------------------------------------------------------ GET /performance/metrics


def test_performance_metrics_record_a_snapshot_and_later_calls_carry_the_history(client, ana) -> None:
    first = client.get(f"{_BASE}/performance/metrics").json()
    second = client.get(f"{_BASE}/performance/metrics").json()

    assert first["historical_context"] is None
    assert second["historical_context"] == {"samples_count": 1, "avg_cpu_last_10": 20, "avg_memory_last_10": 30}
    assert [s["cpu_percent"] for s in ana.state["performance_history"]] == [20, 20]


# ------------------------------------------------------------------ GET /communication/patterns


def test_communication_patterns_without_api_patterns_carry_a_timestamp_and_no_insights(client, ana) -> None:
    body = client.get(f"{_BASE}/communication/patterns").json()

    assert body["pattern_insights"] == []
    assert body["analysis_timestamp"]


def test_communication_patterns_flag_slow_busy_and_failing_endpoints(client, ana) -> None:
    slow = {"endpoint": "/s", "avg_response_time": 2.0, "frequency": 20, "error_rate": 0.0}
    failing = {"endpoint": "/f", "avg_response_time": 0.1, "frequency": 1, "error_rate": 9.0}
    ana.ctl.analyze_communication_patterns.return_value = {"api_patterns": [slow, failing]}

    insights = client.get(f"{_BASE}/communication/patterns").json()["pattern_insights"]

    assert [(i["type"], i["details"]) for i in insights] == [
        ("performance_concern", [slow]),
        ("reliability_concern", [failing]),
    ]
    assert insights[0]["message"] == "Found 1 high-frequency endpoints with high latency"


# ------------------------------------------------------------------ GET /usage/statistics


def test_usage_statistics_carry_the_analysis_period_of_the_session(client, ana) -> None:
    ana.state["session_start"] = "session-0"
    ana.state["api_call_patterns"].extend([{"timestamp": "t"}] * 3)

    body = client.get(f"{_BASE}/usage/statistics").json()

    assert body["api_usage"] == {"calls": 1}
    assert body["analysis_period"]["start_time"] == "session-0"
    assert body["analysis_period"]["data_points"] == 3
    assert body["analysis_period"]["current_time"]


# ------------------------------------------------------------------ GET /realtime/metrics


def test_realtime_metrics_count_only_the_calls_of_the_last_minute(client, ana) -> None:
    now = datetime.now(tz=timezone.utc)
    ana.state["api_call_patterns"].extend(
        [{"timestamp": now.isoformat()}, {"timestamp": (now - timedelta(hours=1)).isoformat()}]
    )

    body = client.get(f"{_BASE}/realtime/metrics").json()

    assert body["recent_api_calls"] == 1
    assert body["active_connections"] == 0
    assert body["system_metrics"] == {"cpu": {"value": 7, "unit": "%", "category": "system", "metadata": {"k": 1}}}
    assert body["performance_snapshot"] == {"cpu_percent": 10, "memory_percent": 20, "disk_percent": 30}


# ------------------------------------------------------------------ POST /events/track


def test_an_event_is_persisted_to_redis_and_acknowledged_by_type_and_timestamp(client, ana) -> None:
    response = client.post(f"{_BASE}/events/track", json=_EVENT)

    assert response.json() == {"status": "tracked", "event_id": "noted_t1", "broadcast_count": 0}
    key, payload = ana.redis.lpush.await_args.args
    assert key == "analytics:events"
    assert json.loads(payload)["event_type"] == "noted"
    ana.redis.ltrim.assert_awaited_once_with("analytics:events", 0, 9999)


def test_an_event_is_still_tracked_when_redis_is_unavailable(client, ana) -> None:
    ana.ctl.get_redis_connection.return_value = None

    assert client.post(f"{_BASE}/events/track", json=_EVENT).json()["status"] == "tracked"


def test_an_api_call_event_updates_the_call_tracking(client, ana) -> None:
    data = {"endpoint": "/x", "response_time": 0.25, "status_code": 503}

    client.post(f"{_BASE}/events/track", json={**_EVENT, "event_type": "api_call", "data": data})

    ana.ctl.track_api_call.assert_awaited_once_with("/x", 0.25, 503)


def test_a_websocket_activity_event_counts_its_activity_type(client, ana) -> None:
    data = {"activity_type": "join"}

    client.post(f"{_BASE}/events/track", json={**_EVENT, "event_type": "websocket_activity", "data": data})

    assert ana.ctl.websocket_activity == {"join": 1}


def test_an_event_is_broadcast_and_a_peer_that_fails_is_dropped(client, ana) -> None:
    good, dead = _Peer(), _Peer(alive=False)
    ana.state["websocket_connections"].update({good, dead})

    body = client.post(f"{_BASE}/events/track", json=_EVENT).json()

    assert body["broadcast_count"] == 1
    assert [m["type"] for m in good.sent] == ["analytics_event"]
    assert ana.state["websocket_connections"] == {good}


@pytest.mark.parametrize("body", [{}, {"event_type": "noted"}, {**_EVENT, "data": "text"}])
def test_an_event_missing_a_field_or_with_the_wrong_type_is_a_422(client, ana, body) -> None:
    assert client.post(f"{_BASE}/events/track", json=body).status_code == 422
    ana.redis.lpush.assert_not_awaited()


# ------------------------------------------------------------------ GET /trends/historical


def _call(when: datetime, status: int = 500) -> str:
    return json.dumps({"timestamp": when.isoformat(), "response_time": 0.5, "status_code": status})


def test_trends_without_redis_are_only_the_detected_trends(client, ana) -> None:
    ana.ctl.get_redis_connection.return_value = None

    assert client.get(f"{_BASE}/trends/historical").json() == {"trends": {"cpu": "flat"}}


def test_trends_aggregate_the_calls_inside_the_window_by_hour(client, ana) -> None:
    now = datetime.now(tz=timezone.utc)
    ana.redis.lrange.return_value = [_call(now), _call(now - timedelta(hours=30)), "not json"]

    body = client.get(f"{_BASE}/trends/historical", params={"hours": 24}).json()

    assert body["analysis_period_hours"] == 24
    assert body["total_historical_calls"] == 1
    assert body["hourly_patterns"] == {
        now.isoformat()[:13]: {"calls": 1, "avg_response_time": 0.5, "errors": 1, "error_rate": 100.0}
    }


def test_trends_with_no_call_in_the_window_add_no_hourly_block(client, ana) -> None:
    body = client.get(f"{_BASE}/trends/historical").json()

    assert body == {"trends": {"cpu": "flat"}}


def test_trends_report_a_redis_read_failure_in_place_without_the_cause(client, ana) -> None:
    ana.redis.lrange.side_effect = RuntimeError(LEAK)

    response = client.get(f"{_BASE}/trends/historical")

    assert response.json() == {"trends": {"cpu": "flat"}, "redis_error": "Failed to retrieve historical analytics data"}
    assert LEAK not in response.text


@pytest.mark.parametrize("hours", [0, 169, "x"])
def test_trends_hours_outside_one_to_a_week_is_a_422(client, ana, hours) -> None:
    assert client.get(f"{_BASE}/trends/historical", params={"hours": hours}).status_code == 422
    ana.ctl.detect_trends.assert_not_awaited()


# ------------------------------------------------------------------ POST /collection/start and /stop


def test_start_begins_collection_once_and_opens_a_session(client, ana) -> None:
    body = client.post(f"{_BASE}/collection/start").json()

    assert body["status"] == "started"
    assert body["session_id"] == ana.state["session_start"]
    ana.collector.start_collection.assert_awaited_once()


def test_start_does_not_start_a_collector_that_is_already_collecting(client, ana) -> None:
    ana.collector._is_collecting = True

    body = client.post(f"{_BASE}/collection/start").json()

    assert body["metrics_collection"] is True
    ana.collector.start_collection.assert_not_called()


def test_stop_stops_a_collecting_collector_and_reports_the_session(client, ana) -> None:
    ana.collector._is_collecting = True
    ana.state["session_start"] = "session-0"

    body = client.post(f"{_BASE}/collection/stop").json()

    assert body["status"] == "stopped"
    assert body["session_duration"] == "session-0"
    ana.collector.stop_collection.assert_awaited_once()


def test_stop_of_an_idle_collector_still_succeeds_and_stops_nothing(client, ana) -> None:
    body = client.post(f"{_BASE}/collection/stop").json()

    assert body["session_duration"] == "unknown"
    ana.collector.stop_collection.assert_not_called()


# ------------------------------------------------------------------ GET /status


def test_status_reports_the_collector_the_tracked_data_and_redis_per_database(client, ana) -> None:
    ana.state["api_call_patterns"].extend([{"timestamp": "t"}] * 2)
    ana.state["code_analysis_cache"] = {"src": {}}

    body = client.get(f"{_BASE}/status").json()

    assert body["analytics_system"] == "operational"
    assert body["collection_status"] == {"is_collecting": False, "buffer_size": 2, "retention_hours": 24}
    assert body["websocket_status"] == {"active_connections": 0, "total_events_tracked": 2}
    assert body["data_status"]["communication_chains"] == 1
    assert body["data_status"]["cached_source_count"] == 1
    assert body["integration_status"]["code_analysis_tools"] == {"pylint": True}
    assert set(body["integration_status"]["redis_connectivity"].values()) == {"connected"}


def test_status_marks_a_database_without_a_connection_as_failed(client, ana) -> None:
    ana.ctl.get_redis_connection.return_value = None

    body = client.get(f"{_BASE}/status").json()

    assert set(body["integration_status"]["redis_connectivity"].values()) == {"failed"}


def test_status_marks_an_unreachable_database_as_error_without_the_cause(client, ana) -> None:
    ana.ctl.get_redis_connection.side_effect = RuntimeError(LEAK)

    response = client.get(f"{_BASE}/status")

    assert set(response.json()["integration_status"]["redis_connectivity"].values()) == {"error"}  # #22947
    assert LEAK not in response.text


async def test_a_failed_performance_collection_reports_unavailable_without_its_cause() -> None:
    from api.analytics_controller import AnalyticsController

    controller = object.__new__(AnalyticsController)  # no import-time collectors: only the failing one
    controller.metrics_collector = SimpleNamespace(collect_all_metrics=AsyncMock(side_effect=RuntimeError(LEAK)))

    metrics = await controller.collect_performance_metrics()

    assert metrics == {"error": "unavailable"}  # #22947: the controller's own caught failure stays generic
    assert LEAK not in repr(metrics)
