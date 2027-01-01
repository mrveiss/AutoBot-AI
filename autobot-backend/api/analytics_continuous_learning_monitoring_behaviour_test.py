# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for ``GET /api/continuous-learning/monitoring`` (#22967).

The file monitor is the real one over a temporary folder; only the engine lookup and the admin gate are replaced.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from api import analytics_continuous_learning as learning_api
from tests._behaviour_app import LEAK, assert_error_envelope, behaviour_client, build_app

_PREFIX = "/api/continuous-learning"


def _client(monkeypatch, engine_lookup):
    monkeypatch.setattr(learning_api, "get_continuous_learning_engine", engine_lookup)
    overrides = {learning_api.check_admin_permission: lambda: True}
    return behaviour_client(build_app(learning_api.router, _PREFIX, overrides))


@pytest_asyncio.fixture
async def monitor(tmp_path):
    (tmp_path / "src").mkdir()
    built = learning_api.FileMonitor(str(tmp_path))
    yield built
    await built.stop()


def _status(monkeypatch, monitor) -> dict:
    response = _client(monkeypatch, AsyncMock(return_value=SimpleNamespace(monitor=monitor))).get(
        f"{_PREFIX}/monitoring"
    )
    assert response.status_code == 200
    return response.json()


def test_a_stopped_monitor_reports_nothing_measured(monkeypatch, monitor):
    assert _status(monkeypatch, monitor) == {
        "state": "stopped",
        "started_at": None,
        "uptime_seconds": 0,
        "files_monitored": 0,
        "directories_watched": [],
        "events_queue_size": 0,
        "last_event_time": None,
    }


@pytest.mark.asyncio
async def test_a_watched_file_is_not_an_event_until_it_changes(monkeypatch, monitor, tmp_path):
    source = tmp_path / "src" / "a.py"
    await asyncio.to_thread(source.write_text, "a = 1\n", encoding="utf-8")
    await monitor.start(["src"], interval=3600)

    before = _status(monkeypatch, monitor)
    assert (before["state"], before["files_monitored"], before["directories_watched"]) == ("running", 1, ["src"])
    assert (before["events_queue_size"], before["last_event_time"]) == (0, None)

    await asyncio.to_thread(source.write_text, "a = 2\n", encoding="utf-8")
    await monitor._check_for_changes()

    after = _status(monkeypatch, monitor)
    assert after["events_queue_size"] == 1 and after["last_event_time"] is not None


def test_a_failing_engine_answers_the_error_envelope(monkeypatch):
    response = _client(monkeypatch, AsyncMock(side_effect=RuntimeError(LEAK))).get(f"{_PREFIX}/monitoring")

    assert_error_envelope(
        response, 500, "server_error", "get_monitoring_status", prefix="ANALYTICS_CONTINUOUS_LEARNING"
    )
