# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""GET /stats answers the statistics; the status-loop variable no longer shadows the status dict."""

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.scheduler as route
from auth_middleware import check_admin_permission, get_current_user
from workflow_scheduler import WorkflowPriority, WorkflowStatus

_STATUS = {"running": True, "queued_workflows": 2, "active_workflows": 1}


class _Scheduler:
    def get_scheduler_status(self):
        return dict(_STATUS)

    def list_scheduled_workflows(self):
        return [
            SimpleNamespace(
                priority=WorkflowPriority.HIGH,
                status=WorkflowStatus.PENDING,
                template_id="tpl-a",
                estimated_duration_minutes=10,
            ),
            SimpleNamespace(
                priority=WorkflowPriority.LOW,
                status=WorkflowStatus.PENDING,
                template_id=None,
                estimated_duration_minutes=20,
            ),
        ]


def _client(monkeypatch):
    app = FastAPI()
    app.include_router(route.router, prefix="/scheduler")
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[get_current_user] = lambda: {"username": "admin", "role": "admin"}
    monkeypatch.setattr(route, "get_workflow_scheduler", lambda: _Scheduler())
    return TestClient(app)


def test_stats_answers_200_with_status_fields_and_distribution(monkeypatch):
    response = _client(monkeypatch).get("/scheduler/stats")

    assert response.status_code == 200
    stats = response.json()["statistics"]
    for key, value in _STATUS.items():
        assert stats[key] == value
    assert stats["status_distribution"][WorkflowStatus.PENDING.name] == 2
    assert stats["priority_distribution"][WorkflowPriority.HIGH.name] == 1
    assert stats["template_usage"] == {"tpl-a": 1}
    assert stats["average_duration_minutes"] == 15.0
    assert stats["duration_range"] == {"min": 10, "max": 20}
