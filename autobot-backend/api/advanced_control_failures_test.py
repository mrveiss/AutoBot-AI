# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Failure answers of the advanced-control and service-monitor routes.

Pins three defects: the system-health failure answer must validate against its
response model, and the service probe and the takeover routes must keep
exception text out of the client response. Self-contained: the routers are
mounted on a bare app, the admin gate is an overridden dependency, and the
collaborators are patched at the names the handlers look them up by.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import advanced_control as control_api
from api import desktop_page_availability, service_monitor

SENTINEL = "SENTINEL-internal-detail"


@pytest.fixture(autouse=True)
def _no_desktop_probe(monkeypatch):
    monkeypatch.setattr(desktop_page_availability, "probe_vnc_status", AsyncMock(return_value={"accessible": True}))


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(control_api.router, prefix="/control")
    app.include_router(service_monitor.router, prefix="/monitor")
    app.dependency_overrides[control_api.check_admin_permission] = lambda: True
    return TestClient(app)


def _manager(**methods) -> SimpleNamespace:
    base = {
        "get_pending_requests": AsyncMock(return_value=[]),
        "get_active_sessions": AsyncMock(return_value=[]),
        "_paused_count": AsyncMock(return_value=0),
    }
    base.update(methods)
    return SimpleNamespace(**base)


def _desktop() -> SimpleNamespace:
    vnc = SimpleNamespace(vnc_available=True, novnc_available=True, active_sessions={})
    return SimpleNamespace(vnc_manager=vnc)


def test_system_health_failure_answers_a_valid_unhealthy_body() -> None:
    manager = _manager(get_pending_requests=AsyncMock(side_effect=RuntimeError(SENTINEL)))
    with (
        patch.object(control_api, "get_takeover_manager", return_value=manager),
        patch.object(control_api, "get_desktop_streaming", return_value=_desktop()),
    ):
        response = _client().get("/control/system/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "unhealthy"
    assert body["pending_takeovers"] is None
    assert body["paused_tasks"] is None
    assert SENTINEL not in response.text


def test_system_health_success_keeps_real_counts() -> None:
    with (
        patch.object(control_api, "get_takeover_manager", return_value=_manager()),
        patch.object(control_api, "get_desktop_streaming", return_value=_desktop()),
    ):
        response = _client().get("/control/system/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
    assert response.json()["pending_takeovers"] == 0


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (ValueError(SENTINEL), 404, "Takeover request not found or no longer pending"),
        (RuntimeError(SENTINEL), 409, "Too many concurrent takeover sessions; try again later"),
    ],
)
def test_approve_takeover_keeps_exception_text_out(error, status, detail) -> None:
    manager = SimpleNamespace(approve_takeover=AsyncMock(side_effect=error))
    with patch.object(control_api, "get_takeover_manager", return_value=manager):
        response = _client().post("/control/takeover/req-1/approve", json={"human_operator": "op"})
    assert response.status_code == status
    assert response.json()["detail"] == detail
    assert SENTINEL not in response.text


def test_takeover_action_keeps_exception_text_out() -> None:
    manager = SimpleNamespace(execute_takeover_action=AsyncMock(side_effect=ValueError(SENTINEL)))
    with patch.object(control_api, "get_takeover_manager", return_value=manager):
        response = _client().post(
            "/control/takeover/sessions/s-1/action", json={"action_type": "click", "action_data": {}}
        )
    assert response.status_code == 404
    assert response.json()["detail"] == "Takeover session not found or not active"
    assert SENTINEL not in response.text


def _failing_http_client() -> Mock:
    return Mock(tracked_request=Mock(side_effect=Exception(SENTINEL)))


@pytest.mark.asyncio
async def test_http_health_failure_reports_fixed_message() -> None:
    with patch.object(service_monitor, "get_http_client", return_value=_failing_http_client()):
        status, message = await service_monitor._check_http_health("http://probe.invalid/health")
    assert (status, message) == ("offline", "Unreachable")


def test_services_route_keeps_probe_exception_text_out() -> None:
    with (
        patch.object(service_monitor, "get_http_client", return_value=_failing_http_client()),
        patch.object(service_monitor, "_check_redis_health", AsyncMock(return_value=("online", "Connected"))),
    ):
        response = _client().get("/monitor/services")
    assert response.status_code == 200
    assert "Unreachable" in response.text
    assert SENTINEL not in response.text
