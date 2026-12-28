# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The quality score's security factor counts ONE source's problems (#22198)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from api import analytics_code as mod
from tests.fixtures.paged_collection import PagedCollection
from utils import chroma_paging


def test_the_security_read_names_the_source_and_the_problem_types():
    collection = PagedCollection([("p1", {}, ""), ("p2", {}, "")], filter_where=False)
    with patch("api.codebase_analytics.storage.get_code_collection", return_value=collection):
        score = mod._calculate_security_score({"codebase_metrics": {"total_files": 10}}, "src-1")
    where = collection.calls[0]["where"]
    assert {"source_id": "src-1"} in where["$and"] and {"type": "problem"} in where["$and"]
    assert score == 80.0


def _count(rows, monkeypatch, page=2):
    monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", page)
    monkeypatch.setattr(mod, "METADATA_PAGE_SIZE", page)
    collection = PagedCollection([(f"p{i}", {}, "") for i in range(rows)], filter_where=False)
    with patch("api.codebase_analytics.storage.get_code_collection", return_value=collection):
        return mod._security_issue_count("src-1"), collection


def test_the_security_count_pages_a_collection_larger_than_one_page(monkeypatch):
    count, collection = _count(5, monkeypatch)
    assert count == 5 and collection.offsets() == [0, 2, 4]


def test_the_security_count_of_an_exact_page_multiple_ends_on_an_empty_read(monkeypatch):
    count, collection = _count(4, monkeypatch)
    assert count == 4 and collection.offsets() == [0, 2, 4]


def test_the_security_count_of_an_empty_collection_is_zero_not_none(monkeypatch):
    assert _count(0, monkeypatch)[0] == 0


def test_a_failure_mid_scan_leaves_no_score_factor(monkeypatch):
    monkeypatch.setattr(mod, "METADATA_PAGE_SIZE", 2)
    collection = PagedCollection([(f"p{i}", {}, "") for i in range(6)], filter_where=False, fail_at_call=2)
    with patch("api.codebase_analytics.storage.get_code_collection", return_value=collection):
        score = mod._calculate_security_score({"codebase_metrics": {"total_files": 10}}, "src-1")
    assert score == 0.0  # the unknown-score answer, exactly as when the single read failed


def test_the_quality_score_route_requires_a_source():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.codebase_analytics.endpoints.shared import require_source_access
    from auth_middleware import check_admin_permission

    app = FastAPI()
    app.include_router(mod.router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    # Isolate the query validation from the route-level source-access dependency.
    app.dependency_overrides[require_source_access] = lambda: None
    response = TestClient(app, raise_server_exceptions=False).get("/code/metrics/quality-score")
    assert response.status_code == 422


def test_an_unresolvable_source_is_a_404_for_the_quality_score():
    import asyncio
    from unittest.mock import AsyncMock

    import pytest

    from api.codebase_analytics.endpoints.shared import UnresolvedSourceError

    with patch.object(mod, "resolve_scan_root", new=AsyncMock(side_effect=UnresolvedSourceError("src-x"))):
        with pytest.raises(UnresolvedSourceError) as exc:
            asyncio.run(mod.get_code_quality_score(source_id="src-x", admin_check=True))
    assert exc.value.status_code == 404


def _recording_controller(state, scanned):
    """A controller that records each scan and caches it under the scanned source only."""

    class Controller:
        async def perform_code_analysis(self, request, source_id):
            scanned.append((source_id, request.target_path))
            result = {"timestamp": f"t-{source_id}", "codebase_metrics": {"total_files": len(scanned)}}
            state["code_analysis_cache"][source_id] = result
            return result

    return Controller()


def test_one_sources_analysis_is_never_served_for_another(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    state = {"code_analysis_cache": {}, "last_analysis_time": None}
    roots = {"src-a": tmp_path / "a", "src-b": tmp_path / "b"}
    scanned = []

    async def root_of(source_id):
        return roots[source_id]

    async def score(source_id):
        return await mod.get_code_quality_score(source_id=source_id, admin_check=True)

    with (
        patch.object(mod, "analytics_state", state),
        patch.object(mod, "analytics_controller", _recording_controller(state, scanned)),
        patch.object(mod, "resolve_scan_root", new=AsyncMock(side_effect=root_of)),
    ):
        first, second, again = (asyncio.run(score(s)) for s in ("src-a", "src-b", "src-a"))
    assert first["last_analysis"] == "t-src-a" and second["last_analysis"] == "t-src-b"
    assert scanned == [("src-a", str(roots["src-a"])), ("src-b", str(roots["src-b"]))]  # A reused, B scanned itself
    assert again["last_analysis"] == "t-src-a"


def test_status_reports_a_cached_source_count_without_ids_or_content():
    import asyncio
    from unittest.mock import AsyncMock

    from api import analytics as analytics_mod
    from api.analytics_code_cache import cached_source_count

    state = {"code_analysis_cache": {"src-b": {"secret": 1}, "src-a": {"secret": 2}}, "last_analysis_time": None}
    assert cached_source_count(state) == 2
    assert cached_source_count({}) == 0
    controller = MagicMock()
    controller.code_tools_available = AsyncMock(return_value={"code_analysis_suite": False, "code_index_mcp": False})
    with patch.object(mod, "analytics_state", state), patch.object(mod, "analytics_controller", controller):
        status = asyncio.run(mod.get_code_analysis_status(admin_check=True))
    assert status["cache_status"]["cached_source_count"] == 2
    assert "src-a" not in str(status) and "src-b" not in str(status)
    assert status["cache_status"]["has_cached_results"] is True
    with (
        patch.object(analytics_mod, "analytics_state", state),
        patch.object(analytics_mod, "analytics_controller", controller),
    ):
        brief = asyncio.run(analytics_mod._get_code_analysis_status())
    assert brief["cached_source_count"] == 2 and "secret" not in str(brief)
    assert "src-a" not in str(brief) and "src-b" not in str(brief)


def test_the_production_cache_writer_keeps_each_source_entry_separate():
    import asyncio

    from api import analytics_controller as controller_mod

    state = {"code_analysis_cache": {}, "last_analysis_time": None}
    write = controller_mod.AnalyticsController._cache_analysis
    with patch.object(controller_mod, "analytics_state", state):
        asyncio.run(write(None, "src-a", {"v": "a1"}))
        asyncio.run(write(None, "src-b", {"v": "b1"}))
        asyncio.run(write(None, "src-a", {"v": "a2"}))
    assert state["code_analysis_cache"] == {"src-a": {"v": "a2"}, "src-b": {"v": "b1"}}
    assert state["last_analysis_time"] is not None


def test_the_status_lists_the_details_of_each_available_analysis_tool(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    suite, index = tmp_path / "suite", tmp_path / "index"
    (suite / "scripts").mkdir(parents=True)
    (suite / "scripts" / "scan.py").write_text("", encoding="utf-8")
    index.mkdir()
    (index / "pyproject.toml").write_text("", encoding="utf-8")
    controller = MagicMock(code_analysis_path=suite, code_index_path=index)
    controller.code_tools_available = AsyncMock(return_value={"code_analysis_suite": True, "code_index_mcp": True})
    with patch.object(mod, "analytics_state", {}), patch.object(mod, "analytics_controller", controller):
        status = asyncio.run(mod.get_code_analysis_status(admin_check=True))
    assert status["code_analysis_suite"]["path"] == str(suite)
    assert [p.name for p in status["code_analysis_suite"]["scripts_available"]] == ["scan.py"]
    assert status["code_index_mcp"] == {"path": str(index), "config_available": True}
