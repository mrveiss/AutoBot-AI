# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22382: ``POST /development/search-code`` runs the in-repo code search on a source the caller may read."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import code_search
from api.ai_stack_integration import router
from api.schemas_code import CodeSearchSearchResultResponse
from auth_middleware import check_admin_permission, get_current_user


def _post(source: object | None, visible: bool, search: AsyncMock):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1", "role": "admin"}
    stats = SimpleNamespace(search_time_ms=1.0, npu_acceleration_used=False, redis_cache_hit=False)
    agent = MagicMock()
    agent.get_search_stats.return_value = stats
    with (
        patch("api.codebase_analytics.source_storage.get_source", AsyncMock(return_value=source)),
        patch("api.codebase_analytics.source_storage._is_visible", return_value=visible),
        patch("api.codebase_analytics.source_paths.holds_foreign_clone", return_value=False),
        patch.object(code_search, "search_codebase", search),
        patch.object(code_search, "_get_code_search_agent", return_value=agent),
    ):
        return TestClient(app).post("/development/search-code", json={"query": "auth", "source_id": "src-a"})


def test_an_authorized_source_returns_its_results():
    hit = SimpleNamespace(
        file_path="a.py", content="def auth():", line_number=3, confidence=0.9, context_lines=[], metadata={}
    )
    search = AsyncMock(return_value=[hit])

    response = _post(object(), True, search)

    assert response.status_code == 200
    assert [r["file_path"] for r in response.json()["results"]] == ["a.py"]
    assert search.await_args.kwargs["source_id"] == "src-a"


def test_the_route_declares_the_fields_it_returns():
    route = next(r for r in router.routes if r.path == "/development/search-code")

    assert route.response_model is CodeSearchSearchResultResponse


@pytest.mark.parametrize("source", [None, object()], ids=["unknown", "foreign"])
def test_an_unknown_or_foreign_source_is_a_404_and_nothing_is_searched(source):
    search = AsyncMock(return_value=[])

    response = _post(source, False, search)

    assert response.status_code == 404
    search.assert_not_awaited()
