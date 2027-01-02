# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``GET /last-results/{section}``: access before the read, and what each outcome answers (#20491)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth_middleware
from api.codebase_analytics import source_storage
from api.codebase_analytics.endpoints import last_results, pattern_analysis, shared
from api.codebase_analytics.router import router
from api.codebase_analytics.source_models import CodeSource, SourceAccess
from utils import celery_task_status
from utils.last_analysis_results import LastResultUnreadable, StoredResult

SOURCE = CodeSource(name="alpha", owner_id="alice", access=SourceAccess.PRIVATE)
URL = f"/last-results/dependencies?source_id={SOURCE.id}"


@pytest.fixture
def call(monkeypatch):
    """A GET as *user*, with the store read stood in; returns the response and the read."""
    monkeypatch.setattr(source_storage, "get_source", AsyncMock(return_value=SOURCE))
    monkeypatch.setattr(source_storage, "get_source_or_none_if_unreadable", AsyncMock(return_value=SOURCE))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[auth_middleware.check_admin_permission] = lambda: True

    def run(user="alice", url=URL, **read):
        monkeypatch.setattr(auth_middleware, "get_current_user", AsyncMock(return_value={"id": user}))
        reader = AsyncMock(**read)
        monkeypatch.setattr(last_results, "last_analysis_result", reader)
        return TestClient(app, raise_server_exceptions=False).get(url), reader

    return run


def test_a_caller_without_source_access_is_refused_before_the_read(call):
    response, reader = call(user="bob", return_value=None)

    assert response.status_code == 404
    reader.assert_not_awaited()


def test_nothing_kept_is_no_data(call):
    response, _ = call(return_value=None)

    assert (response.status_code, response.json()["status"]) == (200, "no_data")


def test_a_kept_result_is_served_with_when_it_finished(call):
    kept = StoredResult("2026-01-01T00:00:00+00:00", None, {"modules": 3})

    response, _ = call(return_value=kept)

    body = response.json()
    assert (body["status"], body["result"], body["completed_at"]) == ("success", {"modules": 3}, kept.completed_at)


def test_a_result_too_large_to_keep_says_so(call):
    response, _ = call(return_value=StoredResult("2026-01-01T00:00:00+00:00", None, None))

    assert (response.json()["status"], response.json()["result"]) == ("too_large", None)


def test_an_unreadable_store_is_503_without_the_reason(call):
    response, _ = call(side_effect=LastResultUnreadable("internal detail"))

    assert response.status_code == 503
    assert "internal detail" not in response.text


def test_an_unknown_section_is_refused(call):
    response, reader = call(url=f"/last-results/nothing?source_id={SOURCE.id}", return_value=None)

    assert response.status_code == 422
    reader.assert_not_awaited()


@pytest.mark.parametrize(
    "section,expected", [("pattern_summary", ("running", "task-1")), ("dependencies", (None, None))]
)
def test_a_going_pattern_run_is_named(call, monkeypatch, section, expected):
    going = AsyncMock(return_value={"status": "running", "task_id": "task-1"})
    monkeypatch.setattr(celery_task_status, "get_latest_task_status", going)

    response, _ = call(url=f"/last-results/{section}?source_id={SOURCE.id}", return_value=None)

    assert (response.json()["latest_run"], response.json()["latest_task_id"]) == expected


def test_the_answer_is_encoded_off_the_event_loop(call, monkeypatch):
    real, seen = last_results._response_bytes, []

    def recorded(fields):
        try:
            asyncio.get_running_loop()
            seen.append("loop")
        except RuntimeError:
            seen.append("worker")
        return real(fields)

    monkeypatch.setattr(last_results, "_response_bytes", recorded)

    call(return_value=None)

    assert seen == ["worker"]


@pytest.mark.parametrize(
    "narrowed,named", [({}, True), ({"path": "pkg"}, False), ({"enable_regex_detection": False}, False)]
)
def test_only_a_whole_pattern_run_is_named(monkeypatch, narrowed, named):
    async def path_in(_source_id, path):
        return f"/srv/s1/{path}" if path else "/srv/s1"

    store = AsyncMock()
    monkeypatch.setattr(pattern_analysis, "scan_path_in_source", path_in)
    monkeypatch.setattr(pattern_analysis, "store_latest_task_id", store)
    monkeypatch.setattr(pattern_analysis, "run_pattern_analysis", MagicMock(**{"delay.return_value.id": "task-1"}))
    monkeypatch.setattr(pattern_analysis, "get_current_user", AsyncMock(return_value={"id": "alice"}))
    monkeypatch.setattr(shared, "authorize_source_access", AsyncMock())
    request = pattern_analysis.PatternAnalysisRequest(source_id="s1", **narrowed)

    asyncio.run(pattern_analysis.start_pattern_analysis(request, object()))

    assert store.await_count == int(named)
