# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.monitoring`` HTTP endpoints (#22754).

Replaces the ``inspect.getsource`` string assertions that ``TestBatch59`` to ``TestBatch63`` made about
``api.monitoring``. The contract judged here is what a caller sees: the admin gate (403), the success shapes,
the refusals of bad input (422), the effect on the monitor, and the ``@with_error_handling`` envelope
(``MONITORING`` prefix, category ``server_error``) when a collaborator raises, which never echoes the cause.

The performance monitor, its collectors, AlertManager, the hardware probes and the service health probes are
doubles patched at the names ``api/monitoring.py`` uses; authentication is overridden, so no host metric is read.
The WebSocket endpoint is judged in ``monitoring_realtime_behaviour_test.py``.
"""

from __future__ import annotations

import asyncio
import time
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from api import monitoring as monitoring_api
from api import service_monitor
from autobot_shared.status_enums import Severity
from tests._behaviour_app import LEAK, assert_error_envelope, behaviour_client, build_app

_MON = "/api/monitoring"
_UNKNOWN_SEVERITY = "weird"  # a value outside the Severity vocabulary
_error = partial(assert_error_envelope, prefix="MONITORING")  # error_code_prefix="MONITORING" on every handler
_THRESHOLD = {"category": "gpu", "metric": "util", "threshold": 90, "comparison": "gt"}


class _Boom:
    """A performance monitor whose every attribute read raises, to drive the boundary's 500 envelope."""

    def __getattr__(self, _name):
        raise RuntimeError(LEAK)


class _Metric:
    """One buffered sample: a timestamp plus values, exported through ``__dict__`` and ``to_query_dict``."""

    def __init__(self, timestamp: float, **values) -> None:
        self.timestamp = timestamp
        self.__dict__.update(values)

    def to_query_dict(self) -> dict:
        return dict(self.__dict__)


def _alert(timestamp: float, severity: str = "warning", category: str = "gpu") -> dict:
    return {
        "category": category,
        "severity": severity,
        "message": f"{category} {severity}",
        "recommendation": "look",
        "timestamp": timestamp,
    }


def _idle_monitor() -> SimpleNamespace:
    """An idle performance monitor with empty buffers."""
    return SimpleNamespace(
        monitoring_active=False,
        start_time=time.time(),
        collection_interval=5.0,
        gpu_metrics_buffer=[],
        npu_metrics_buffer=[],
        multimodal_metrics_buffer=[],
        system_metrics_buffer=[],
        service_metrics_buffer={},
        performance_alerts=[],
        performance_baselines={},
        redis_client=None,
        _calculate_performance_trends=MagicMock(return_value={"cpu": "up"}),
    )


def _hardware() -> SimpleNamespace:
    return SimpleNamespace(
        get_npu_status=AsyncMock(return_value={"npu": 1}),
        get_gpu_status=AsyncMock(return_value={"gpu": 1}),
        get_system_resources=AsyncMock(return_value={"cpu": 1}),
    )


def _doubles() -> SimpleNamespace:
    """A double for each collaborator the endpoints reach."""
    return SimpleNamespace(
        perf=_idle_monitor(),
        dashboard=AsyncMock(return_value={}),
        collect=AsyncMock(return_value={"collection_successful": True}),
        recs=AsyncMock(return_value=[]),
        start=AsyncMock(),
        stop=AsyncMock(),
        add_cb=MagicMock(),
        alerts=AsyncMock(return_value=[]),
        ws=SimpleNamespace(broadcast_update=AsyncMock()),
        hw=_hardware(),
        redis_health=AsyncMock(return_value=("online", "ok")),
        http_health=AsyncMock(return_value=("online", "ok")),
    )


@pytest.fixture
def mon(monkeypatch) -> SimpleNamespace:
    """The doubles, patched in at the names ``api/monitoring.py`` and ``api/service_monitor.py`` use."""
    state = _doubles()
    for name, value in {
        "performance_monitor": state.perf,
        "get_performance_dashboard": state.dashboard,
        "collect_metrics": state.collect,
        "get_optimization_recommendations": state.recs,
        "start_monitoring": state.start,
        "stop_monitoring": state.stop,
        "add_alert_callback": state.add_cb,
        "_fetch_alertmanager_alerts": state.alerts,
        "local_hardware_monitor": state.hw,
        "ws_manager": state.ws,
        "_resolve_service_urls": lambda: ("npu-url", "browser-url", "ollama-url", "chroma-url"),
        # Hermetic: the real registry may reach Redis; no test asserts a host or a port.
        "ConfigRegistry": SimpleNamespace(get=lambda key: "8001" if key.startswith("port.") else "node"),
    }.items():
        monkeypatch.setattr(monitoring_api, name, value)
    monkeypatch.setattr(service_monitor, "_check_redis_health", state.redis_health)
    monkeypatch.setattr(service_monitor, "_check_http_health", state.http_health)
    return state


@pytest.fixture
def app(mon):
    return build_app(monitoring_api.router, _MON, {monitoring_api.check_admin_permission: lambda: True})


@pytest.fixture
def client(app):
    return behaviour_client(app)


def _deny() -> None:
    raise HTTPException(status_code=403, detail="Admin permission required for this operation")


def _perf_boom(mon, monkeypatch) -> None:
    monkeypatch.setattr(monitoring_api, "performance_monitor", _Boom())


def _fails(name: str, attr: str | None = None):
    def breaker(mon, monkeypatch) -> None:
        target = getattr(mon, name)
        (getattr(target, attr) if attr else target).side_effect = RuntimeError(LEAK)

    return breaker


def _services_boom(mon, monkeypatch) -> None:
    monkeypatch.setattr(monitoring_api, "_build_service_list", MagicMock(side_effect=RuntimeError(LEAK)))


# (operation, call, what to break so the handler raises, admin gated)
_ENDPOINTS = [
    ("get_monitoring_status", lambda c: c.get(f"{_MON}/status"), _perf_boom, True),
    ("start_monitoring_endpoint", lambda c: c.post(f"{_MON}/start"), _perf_boom, True),
    ("stop_monitoring_endpoint", lambda c: c.post(f"{_MON}/stop"), _perf_boom, True),
    ("get_dashboard_endpoint", lambda c: c.get(f"{_MON}/dashboard"), _fails("dashboard"), True),
    ("get_dashboard_overview", lambda c: c.get(f"{_MON}/dashboard/overview"), _fails("dashboard"), True),
    ("get_current_metrics", lambda c: c.get(f"{_MON}/metrics/current"), _fails("collect"), True),
    ("query_metrics", lambda c: c.post(f"{_MON}/metrics/query", json={}), _perf_boom, True),
    (
        "get_optimization_recommendations_endpoint",
        lambda c: c.get(f"{_MON}/optimization/recommendations"),
        _fails("recs"),
        True,
    ),
    ("get_performance_alerts", lambda c: c.get(f"{_MON}/alerts"), _perf_boom, True),
    ("check_alerts", lambda c: c.get(f"{_MON}/alerts/check"), _perf_boom, True),
    ("get_alertmanager_alerts", lambda c: c.get(f"{_MON}/alerts/alertmanager"), _fails("alerts"), True),
    ("update_performance_threshold", lambda c: c.post(f"{_MON}/thresholds/update", json=_THRESHOLD), _perf_boom, True),
    ("export_metrics", lambda c: c.get(f"{_MON}/export/metrics"), _perf_boom, True),
    ("test_performance_monitoring", lambda c: c.post(f"{_MON}/test/performance"), _fails("collect"), True),
    ("get_hardware_npu_status", lambda c: c.get(f"{_MON}/hardware/npu"), _fails("hw", "get_npu_status"), True),
    ("get_hardware_gpu_status", lambda c: c.get(f"{_MON}/hardware/gpu"), _fails("hw", "get_gpu_status"), True),
    (
        "get_hardware_system_status",
        lambda c: c.get(f"{_MON}/hardware/system"),
        _fails("hw", "get_system_resources"),
        True,
    ),
    ("get_services_health", lambda c: c.get(f"{_MON}/services/health"), _services_boom, False),
]
_IDS = [e[0] for e in _ENDPOINTS]
_GATED = [e for e in _ENDPOINTS if e[3]]
# Routes this file does not judge: they query Prometheus, which a later batch of #22754 covers.
_NOT_COVERED_HERE = {"get_resource_metrics_history", "get_claude_api_status", "get_github_status"}


def test_every_http_route_is_judged_here_or_named_as_not_covered() -> None:
    routes = {r.endpoint.__name__ for r in monitoring_api.router.routes if isinstance(r, APIRoute)}

    assert routes - {e[0] for e in _ENDPOINTS} == _NOT_COVERED_HERE


@pytest.mark.parametrize(("operation", "call", "breaker", "gated"), _GATED, ids=[e[0] for e in _GATED])
def test_a_non_admin_gets_403_and_nothing_runs(client, app, mon, operation, call, breaker, gated) -> None:
    app.dependency_overrides[monitoring_api.check_admin_permission] = _deny

    response = call(client)

    assert response.status_code == 403
    assert response.json() == {"detail": "Admin permission required for this operation"}
    for double in (mon.dashboard, mon.collect, mon.recs, mon.start, mon.stop, mon.alerts, *vars(mon.hw).values()):
        double.assert_not_awaited()
    assert mon.perf.monitoring_active is False and mon.perf.performance_baselines == {}


@pytest.mark.parametrize(("operation", "call", "breaker", "gated"), _ENDPOINTS, ids=_IDS)
def test_a_failing_collaborator_is_a_fixed_500_envelope_that_never_leaks(
    client, mon, monkeypatch, operation, call, breaker, gated
) -> None:
    breaker(mon, monkeypatch)

    response = call(client)

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


# --------------------------------------------------------------------- GET /status


def test_status_of_an_idle_monitor_reports_zero_uptime_and_the_buffered_counts(client, mon) -> None:
    mon.dashboard.return_value = {"hardware_acceleration": {"gpu": True}}
    mon.perf.gpu_metrics_buffer = [_Metric(1)]
    mon.perf.system_metrics_buffer = [_Metric(1), _Metric(2)]
    mon.perf.performance_alerts = [_alert(1)]

    body = client.get(f"{_MON}/status").json()

    assert body == {
        "active": False,
        "uptime_seconds": 0,
        "collection_interval": 5.0,
        "hardware_acceleration": {"gpu": True},
        "metrics_collected": 3,
        "alerts_count": 1,
    }


def test_status_leaves_out_a_kind_of_hardware_that_could_not_be_detected(client, mon) -> None:
    mon.dashboard.return_value = {"hardware_acceleration": {"gpu_available": False, "npu_available": None}}

    response = client.get(f"{_MON}/status")

    assert response.status_code == 200
    assert response.json()["hardware_acceleration"] == {"gpu_available": False}


def test_status_of_a_running_monitor_reports_its_uptime(client, mon) -> None:
    mon.perf.monitoring_active = True
    mon.perf.start_time = time.time() - 100

    body = client.get(f"{_MON}/status").json()

    assert body["active"] is True
    assert 100 <= body["uptime_seconds"] < 160


# --------------------------------------------------------------------- POST /start, /stop


def test_start_when_already_running_schedules_nothing(client, mon) -> None:
    mon.perf.monitoring_active = True

    response = client.post(f"{_MON}/start")

    assert (response.status_code, response.json()["status"]) == (200, "already_running")
    mon.start.assert_not_awaited()
    mon.add_cb.assert_not_called()


def test_start_schedules_the_monitor_and_registers_an_alert_broadcast(client, mon) -> None:
    response = client.post(f"{_MON}/start")

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["collection_interval"]) == ("started", 5.0)
    mon.start.assert_awaited_once()
    callback = mon.add_cb.call_args.args[0]
    asyncio.run(callback([{"k": 1}]))
    payload = mon.ws.broadcast_update.await_args.args[0]
    assert (payload["type"], payload["alerts"]) == ("performance_alerts", [{"k": 1}])


def test_stop_when_not_running_stops_nothing(client, mon) -> None:
    response = client.post(f"{_MON}/stop")

    assert (response.status_code, response.json()["status"]) == (200, "not_running")
    mon.stop.assert_not_awaited()


def test_stop_halts_a_running_monitor(client, mon) -> None:
    mon.perf.monitoring_active = True

    response = client.post(f"{_MON}/stop")

    assert (response.status_code, response.json()["status"]) == (200, "stopped")
    mon.stop.assert_awaited_once()


# --------------------------------------------------------------------- dashboards, current metrics


@pytest.mark.parametrize("path", ["dashboard", "dashboard/overview"])
def test_a_dashboard_carries_the_dashboard_plus_its_analysis(client, mon, path) -> None:
    mon.dashboard.return_value = {"system": {"memory_usage_percent": 95}}

    response = client.get(f"{_MON}/{path}")

    body = response.json()
    assert response.status_code == 200
    assert body["system"] == {"memory_usage_percent": 95}
    assert set(body["analysis"]) == {"overall_health", "performance_score", "bottlenecks", "resource_utilization"}
    assert body["analysis"]["overall_health"] == "critical"


@pytest.mark.parametrize("collected", [True, False])
def test_current_metrics_reports_the_snapshot_and_whether_collection_succeeded(client, mon, collected) -> None:
    mon.collect.return_value = {"collection_successful": collected, "cpu": 3}

    body = client.get(f"{_MON}/metrics/current").json()

    assert body["metrics"] == {"collection_successful": collected, "cpu": 3}
    assert (body["collection_successful"], type(body["timestamp"])) == (collected, float)


def test_the_performance_test_endpoint_collects_once_and_reports_success(client, mon) -> None:
    body = client.post(f"{_MON}/test/performance").json()

    assert (body["message"], body["metrics_collected"]) == ("Performance monitoring test completed", True)
    mon.collect.assert_awaited_once()


def test_the_performance_test_endpoint_reports_a_failed_collection(client, mon) -> None:
    mon.collect.return_value = {}

    assert client.post(f"{_MON}/test/performance").json()["metrics_collected"] is False


# --------------------------------------------------------------------- recommendations, hardware, services


def test_recommendations_are_returned_as_a_list_of_records(client, mon) -> None:
    rec = {"category": "gpu", "priority": "high", "recommendation": "r", "action": "a", "expected_improvement": "e"}
    mon.recs.return_value = [rec]

    response = client.get(f"{_MON}/optimization/recommendations")

    assert (response.status_code, response.json()) == (200, [rec])


@pytest.mark.parametrize(
    ("path", "attr", "expected"),
    [
        ("npu", "get_npu_status", {"npu": 1}),
        ("gpu", "get_gpu_status", {"gpu": 1}),
        ("system", "get_system_resources", {"cpu": 1}),
    ],
)
def test_a_hardware_endpoint_returns_what_the_local_probe_reports(client, mon, path, attr, expected) -> None:
    response = client.get(f"{_MON}/hardware/{path}")

    assert (response.status_code, response.json()) == (200, expected)
    getattr(mon.hw, attr).assert_awaited_once()


def test_services_health_counts_an_erroring_probe_as_offline(client, mon) -> None:
    mon.http_health.side_effect = [("online", "ok"), RuntimeError(LEAK), ("offline", "x"), ("online", "ok")]

    response = client.get(f"{_MON}/services/health")

    body = response.json()
    assert response.status_code == 200 and LEAK not in response.text
    assert [s["status"] for s in body["services"]] == ["healthy", "healthy", "healthy", "offline", "offline", "healthy"]
    assert [s["name"] for s in body["services"]][:3] == ["Backend API", "Redis", "NPU Worker"]
    assert (body["total_services"], body["healthy_services"], body["critical_services"]) == (6, 4, 2)
    assert (body["overall_status"], body["health_percentage"]) == ("degraded", 67)
    probed = [c.args[0] for c in mon.http_health.await_args_list]
    assert probed == ["npu-url", "ollama-url", "browser-url", "chroma-url"]


# --------------------------------------------------------------------- POST /metrics/query


@pytest.mark.parametrize("path", ["/metrics/query", "/thresholds/update"])
def test_a_request_without_a_body_is_a_422_not_a_500(client, path) -> None:
    # The body used to default to None, so a bodiless POST reached ``.dict()`` / ``.category`` on None: 500.
    response = client.post(f"{_MON}{path}")

    assert response.status_code == 422
    assert LEAK not in response.text


def test_query_returns_only_the_requested_categories_inside_the_time_window(client, mon) -> None:
    now = time.time()
    mon.perf.gpu_metrics_buffer = [_Metric(now - 60, util=1), _Metric(now - 10800, util=9)]
    mon.perf.npu_metrics_buffer = [_Metric(now - 60, util=2)]

    body = client.post(
        f"{_MON}/metrics/query",
        json={"categories": ["gpu", "system"], "include_trends": False, "include_alerts": False},
    ).json()

    assert [m["util"] for m in body["metrics"]["gpu"]] == [1]
    assert set(body["metrics"]) == {"gpu"}
    assert (body["trends"], body["alerts"], body["query"]["time_range_minutes"]) == ({}, [], 10)
    mon.perf._calculate_performance_trends.assert_not_called()


def test_query_without_categories_covers_every_buffer_and_adds_trends_and_recent_alerts(client, mon) -> None:
    now = time.time()
    for buffer in ("gpu", "npu", "system"):
        setattr(mon.perf, f"{buffer}_metrics_buffer", [_Metric(now - 60, util=1)])
    recent, old = {"timestamp": now - 5, "message": "in"}, {"timestamp": now - 99999, "message": "out"}
    mon.perf.performance_alerts = [recent, old]

    body = client.post(f"{_MON}/metrics/query", json={}).json()

    assert set(body["metrics"]) == {"gpu", "npu", "system"}
    assert body["trends"] == {"cpu": "up"}
    assert [a["message"] for a in body["alerts"]] == ["in"]


@pytest.mark.parametrize("minutes", [0, 1441])
def test_query_refuses_a_time_range_outside_one_minute_to_one_day(client, mon, minutes) -> None:
    response = client.post(f"{_MON}/metrics/query", json={"time_range_minutes": minutes})

    assert response.status_code == 422


# --------------------------------------------------------------------- alerts


def test_alerts_come_back_newest_first_and_capped_by_the_limit(client, mon) -> None:
    mon.perf.performance_alerts = [_alert(1), _alert(3), _alert(2)]

    response = client.get(f"{_MON}/alerts", params={"limit": 2})

    assert response.status_code == 200
    assert [a["timestamp"] for a in response.json()] == [3, 2]


def test_alerts_can_be_filtered_by_severity_and_category(client, mon) -> None:
    mon.perf.performance_alerts = [_alert(1, "high"), _alert(2, "warning"), _alert(3, "high", "npu")]

    by_severity = client.get(f"{_MON}/alerts", params={"severity": Severity.HIGH.value}).json()
    by_both = client.get(f"{_MON}/alerts", params={"severity": Severity.HIGH.value, "category": "npu"}).json()

    assert [a["timestamp"] for a in by_severity] == [3, 1]
    assert [a["timestamp"] for a in by_both] == [3]


@pytest.mark.parametrize("limit", [0, 501])
def test_alerts_refuses_a_limit_outside_one_to_five_hundred(client, mon, limit) -> None:
    assert client.get(f"{_MON}/alerts", params={"limit": limit}).status_code == 422


def test_check_alerts_merges_alertmanager_first_and_counts_by_severity_and_source(client, mon) -> None:
    mon.alerts.return_value = [{"severity": Severity.CRITICAL.value, "source": "alertmanager"}]
    mon.perf.performance_alerts = [_alert(1, "warning"), _alert(2, "high")]

    body = client.get(f"{_MON}/alerts/check").json()

    assert [a["source"] for a in body["alerts"]] == ["alertmanager", "performance_monitor", "performance_monitor"]
    assert (body["total_count"], body["critical_count"], body["warning_count"], body["high_count"]) == (3, 1, 1, 1)
    assert body["sources"] == {"alertmanager": 1, "performance_monitor": 2}


def test_the_alertmanager_endpoint_groups_alerts_and_files_an_unknown_severity_under_info(client, mon) -> None:
    mon.alerts.return_value = [
        {"severity": Severity.CRITICAL.value},
        {"severity": _UNKNOWN_SEVERITY},
        {"severity": Severity.HIGH.value},
    ]

    body = client.get(f"{_MON}/alerts/alertmanager").json()

    assert (body["source"], body["total_count"]) == ("alertmanager", 3)
    assert body["alertmanager_url"] == monitoring_api.ServiceURLs.ALERTMANAGER_API
    assert body["by_severity"] == {"critical": 1, "high": 1, "warning": 0, "info": 1}
    assert body["active_alerts"]["info"] == [{"severity": _UNKNOWN_SEVERITY}]


# --------------------------------------------------------------------- POST /thresholds/update


def test_updating_a_known_threshold_replaces_it_and_reports_the_old_value(client, mon) -> None:
    mon.perf.performance_baselines = {"gpu_util": 80.0}

    body = client.post(f"{_MON}/thresholds/update", json=_THRESHOLD).json()

    assert body == {
        "status": "updated",
        "threshold_key": "gpu_util",
        "old_value": 80.0,
        "new_value": 90.0,
        "comparison": "gt",
    }
    assert mon.perf.performance_baselines == {"gpu_util": 90}


def test_an_unknown_threshold_key_is_refused_with_422_and_stores_nothing(client, mon) -> None:
    mon.perf.performance_baselines = {"cpu_load": 4.0}

    response = client.post(f"{_MON}/thresholds/update", json=_THRESHOLD)

    assert response.status_code == 422
    assert "gpu_util" not in response.text
    assert mon.perf.performance_baselines == {"cpu_load": 4.0}


@pytest.mark.parametrize("field", ["category", "metric"])
@pytest.mark.parametrize("bad", ["x" * 65, "Upper", "has space", "dash-ed", ""])
def test_an_overlong_or_invalid_threshold_key_part_is_a_422(client, mon, field, bad) -> None:
    mon.perf.performance_baselines = {"gpu_util": 80.0}

    response = client.post(f"{_MON}/thresholds/update", json={**_THRESHOLD, field: bad})

    assert response.status_code == 422
    assert mon.perf.performance_baselines == {"gpu_util": 80.0}


def test_a_threshold_with_an_unknown_comparison_is_refused_and_changes_nothing(client, mon) -> None:
    mon.perf.performance_baselines = {"gpu_util": 80.0}

    response = client.post(f"{_MON}/thresholds/update", json={**_THRESHOLD, "comparison": "ge"})

    assert response.status_code == 422
    assert mon.perf.performance_baselines == {"gpu_util": 80.0}


# --------------------------------------------------------------------- GET /export/metrics


def _seed_export(mon) -> None:
    now = time.time()
    mon.perf.gpu_metrics_buffer = [_Metric(now - 60, util=1), _Metric(now - 99999, util=9)]
    mon.perf.service_metrics_buffer = {"redis": [_Metric(now - 60, up=1)], "old": [_Metric(now - 99999, up=0)]}


def test_a_json_export_is_an_attachment_of_the_window_s_metrics(client, mon) -> None:
    _seed_export(mon)

    response = client.get(f"{_MON}/export/metrics", params={"format": "json", "time_range_hours": 1})

    body = response.json()
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment; filename=autobot_metrics_")
    assert response.headers["content-disposition"].endswith(".json")
    assert [m["util"] for m in body["gpu_metrics"]] == [1]
    assert set(body["service_metrics"]) == {"redis"}
    assert (body["export_info"]["format"], body["export_info"]["time_range_hours"]) == ("json", 1)


def test_a_csv_export_is_a_header_row_then_one_row_per_value(client, mon) -> None:
    _seed_export(mon)

    response = client.get(f"{_MON}/export/metrics", params={"format": "csv"})

    lines = response.text.splitlines()
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"].endswith(".csv")
    assert lines[0] == "timestamp,category,metric,value,unit"
    assert [line for line in lines if ",gpu,util," in line] and not any(",gpu,util,9," in x for x in lines)


@pytest.mark.parametrize("params", [{"format": "xml"}, {"time_range_hours": 0}, {"time_range_hours": 169}])
def test_an_export_refuses_an_unknown_format_or_a_window_outside_one_hour_to_a_week(client, mon, params) -> None:
    assert client.get(f"{_MON}/export/metrics", params=params).status_code == 422
