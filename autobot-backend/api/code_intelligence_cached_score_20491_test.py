# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``GET security/score/cached`` over HTTP says when the kept score is older than the last sync (#20491)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.codebase_analytics import source_storage
from auth_middleware import check_admin_permission
from testkit.redis_standin import hand_out
from utils import celery_task_status
from utils import last_analysis_results as store


def test_a_kept_score_keeps_its_stale_flag_through_the_response_model(monkeypatch):
    import api.code_intelligence as routes  # inside the test, as the sibling route tests do
    from api.codebase_analytics.endpoints.shared import require_source_access

    hand_out(monkeypatch, fakeredis.aioredis.FakeRedis(), store)
    synced = SimpleNamespace(last_synced="2026-02-01T00:00:00+00:00")
    monkeypatch.setattr(source_storage, "get_source", AsyncMock(return_value=synced))
    monkeypatch.setattr(source_storage, "get_source_or_none_if_unreadable", AsyncMock(return_value=synced))
    monkeypatch.setattr(celery_task_status, "get_latest_task_status", AsyncMock(return_value=None))
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[require_source_access] = lambda: None

    with TestClient(app) as client:
        client.portal.call(
            lambda: store.remember_result(
                store.AnalysisSection.SECURITY_SCORE,
                "src-a",
                {"security_score": 12, "source_id": "src-a"},
                completed_at="2026-01-01T00:00:00+00:00",
            )
        )
        body = client.get("/security/score/cached", params={"source_id": "src-a"}).json()

    assert (body["status"], body["security_score"], body["stale"]) == ("success", 12, True)
