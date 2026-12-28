# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code-intelligence analysis routes read a registered source's checkout, never a caller path (#23164)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_PREFIX = "/source-keyed-test"
# (method, route, the module attribute that receives the checkout)
_ROUTES = (
    ("post", "analyze", "run_isolated"),
    ("get", "health-score", "run_isolated"),
    ("post", "redis/analyze", "run_isolated"),
    ("get", "redis/health-score", "run_isolated"),
    ("post", "security/analyze", "SecurityAnalyzer"),
    ("post", "performance/analyze", "PerformanceAnalyzer"),
    ("get", "performance/score", "PerformanceAnalyzer"),
)
_IDS = [route for _, route, _ in _ROUTES]
_SUMMARY = {
    "performance_score": 90,
    "grade": "A",
    "total_issues": 0,
    "critical_issues": 0,
    "high_issues": 0,
    "files_analyzed": 1,
    "by_severity": {},
    "top_issues": [],
}


def _mod():
    """Imported inside the tests, never at collection (see code_intelligence_evolution_scope_test)."""
    import api.code_intelligence as mod

    return mod


def _shared():
    from api.codebase_analytics.endpoints import shared

    return shared


def _client(real_access: bool = False):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from auth_middleware import check_admin_permission

    app = FastAPI()
    app.include_router(_mod().router, prefix=_PREFIX)
    app.dependency_overrides[check_admin_permission] = lambda: True
    if not real_access:
        app.dependency_overrides[_shared().require_source_access] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


def _call(client, method, route, params, body=None):
    url = f"{_PREFIX}/{route}"
    if method == "get":
        return client.get(url, params=params)
    return client.post(url, params=params, json=body or {})


class _Scanner:
    """Stands in for a scanner class: remembers each checkout it was built for."""

    def __init__(self):
        self.roots: list[str] = []

    def __call__(self, project_root=None, exclude_patterns=None):
        self.roots.append(project_root)
        return SimpleNamespace(results=[], get_summary=lambda: dict(_SUMMARY))


def _scan(method, route, target, source_id, root):
    """One request with the scan itself stubbed; returns (response, the checkouts the scan was given)."""
    mod, seen = _mod(), []

    async def isolated(cls, init_kwargs, name, *args, **kwargs):
        seen.extend(args)
        if args and route in ("analyze", "health-score"):
            return SimpleNamespace(
                anti_patterns=[],
                total_files=1,
                severity_distribution={},
                to_dict=lambda: {"root_path": args[0]},
            )
        return []

    scanner = _Scanner()
    stand_in = isolated if target == "run_isolated" else scanner
    with (
        patch.object(_shared(), "resolve_source_root", AsyncMock(return_value=root)),
        patch.object(mod, target, stand_in),
        patch.object(mod, "run_directory_scan", AsyncMock(return_value=[])),
        patch.object(mod, "RedisOptimizer", _Scanner()),
        patch.dict(mod._redis_health_cache, clear=True),
    ):
        response = _call(_client(), method, route, {"source_id": source_id})
    return response, seen + scanner.roots


@pytest.mark.parametrize("method,route,_target", _ROUTES, ids=_IDS)
def test_a_path_without_a_source_id_is_a_422(method, route, _target, tmp_path):
    path = {"path": str(tmp_path)}
    response = _call(_client(), method, route, path, body=path)
    assert response.status_code == 422
    assert "source_id" in response.text


@pytest.mark.parametrize("method,route,_target", _ROUTES, ids=_IDS)
def test_an_unknown_source_is_a_404_and_nothing_is_scanned(method, route, _target):
    scan = AsyncMock()
    with (
        patch.object(_shared(), "resolve_source_root", AsyncMock(return_value=None)),
        patch.object(_mod(), "run_isolated", scan),
        patch.object(_mod(), "run_directory_scan", scan),
    ):
        response = _call(_client(), method, route, {"source_id": "missing"})
    assert response.status_code == 404
    scan.assert_not_called()


@pytest.mark.parametrize("method,route,_target", _ROUTES, ids=_IDS)
def test_a_foreign_private_source_is_a_404_with_access_enforcement_left_real(method, route, _target, tmp_path):
    from code_sources.source_models import CodeSource, SourceAccess

    private = CodeSource(name="p", clone_path=str(tmp_path), owner_id="alice", access=SourceAccess.PRIVATE)
    with (
        patch("auth_middleware.get_current_user", AsyncMock(return_value={"id": "mallory"})),
        patch("code_sources.source_storage.get_source", AsyncMock(return_value=private)),
        patch.object(_shared(), "resolve_source_root", AsyncMock(return_value=tmp_path)),
    ):
        response = _call(_client(real_access=True), method, route, {"source_id": "x"})
    assert response.status_code == 404


@pytest.mark.parametrize("method,route,target", _ROUTES, ids=_IDS)
def test_two_sources_scan_their_own_checkouts_and_are_named_in_the_response(method, route, target, tmp_path):
    """Neither checkout is a git repository: these routes need files, not history."""
    for source_id in ("src-a", "src-b"):
        root = tmp_path / source_id
        root.mkdir()
        response, scanned = _scan(method, route, target, source_id, root)
        assert response.status_code == 200, response.text
        assert response.json()["source_id"] == source_id
        assert scanned and set(scanned) == {str(root)}


# The routes that answer with a score or a report rather than a scan of their own request (#23164).
_SCORE_ROUTES = (
    ("get", "security/score"),
    ("post", "security/score/analyze"),
    ("get", "security/report"),
    ("get", "performance/report"),
)
_SCORE_IDS = [route for _, route in _SCORE_ROUTES]


@pytest.mark.parametrize("method,route", _SCORE_ROUTES, ids=_SCORE_IDS)
def test_a_score_or_report_route_without_a_source_id_is_a_422(method, route, tmp_path):
    response = _call(_client(), method, route, {"path": str(tmp_path)})
    assert response.status_code == 422
    assert "source_id" in response.text


@pytest.mark.parametrize("method,route", _SCORE_ROUTES, ids=_SCORE_IDS)
def test_a_score_or_report_route_answers_404_for_an_unknown_source(method, route):
    with patch.object(_shared(), "resolve_source_root", AsyncMock(return_value=None)):
        response = _call(_client(), method, route, {"source_id": "missing"})
    assert response.status_code == 404


@pytest.mark.parametrize("method,route", _SCORE_ROUTES[:2], ids=_SCORE_IDS[:2])
def test_the_security_score_scans_and_caches_under_the_resolved_source(method, route, tmp_path):
    """#17767: the cache key and the scanned directory come from the same source id."""
    mod = _mod()
    task = SimpleNamespace(id="task-1")
    with (
        patch.object(_shared(), "resolve_source_root", AsyncMock(return_value=tmp_path)),
        patch.object(mod, "get_latest_task_result", AsyncMock(return_value=None)),
        patch.object(mod, "store_latest_task_id", AsyncMock()) as store,
        patch.object(mod.run_security_analysis, "delay", MagicMock(return_value=task)) as delay,
    ):
        response = _call(_client(), method, route, {"source_id": "src-a", "path": "/somewhere/else"})

    assert response.status_code == 200, response.text
    delay.assert_called_once_with(str(tmp_path), "src-a")
    store.assert_awaited_once_with("sec_task:source_id:src-a:", "task-1")


@pytest.mark.parametrize("route,target", [("security", "SecurityAnalyzer"), ("performance", "PerformanceAnalyzer")])
def test_a_report_scans_the_sources_checkout_and_names_the_source(route, target, tmp_path):
    mod = _mod()
    scanner = MagicMock()
    scanner.return_value.generate_report.return_value = "{}"
    with (
        patch.object(_shared(), "resolve_source_root", AsyncMock(return_value=tmp_path)),
        patch.object(mod, target, scanner),
        patch.object(mod, "run_directory_scan", AsyncMock(return_value=[])),
    ):
        response = _call(_client(), "get", f"{route}/report", {"source_id": "src-a"})

    assert response.status_code == 200, response.text
    assert response.json()["source_id"] == "src-a"
    scanner.assert_called_once_with(project_root=str(tmp_path))


_LEGACY = {"status": "success", "security_score": 12, "path": "/another/checkout"}  # stored before #23164
_OTHER_SOURCE = {"status": "success", "security_score": 12, "source_id": "src-b"}


@pytest.mark.parametrize("stored", [_LEGACY, _OTHER_SOURCE], ids=["no-source", "other-source"])
def test_a_stored_score_that_does_not_name_the_source_is_scanned_again_not_served(stored, tmp_path):
    mod = _mod()
    latest = AsyncMock(return_value={"result": stored, "completed_at": "2026-12-01T10:00:00+00:00"})
    with (
        patch.object(_shared(), "resolve_source_root", AsyncMock(return_value=tmp_path)),
        patch.object(mod, "get_latest_task_result", latest),
        patch.object(mod, "store_latest_task_id", AsyncMock()),
        patch.object(mod.run_security_analysis, "delay", MagicMock(return_value=SimpleNamespace(id="t"))) as delay,
    ):
        score = _call(_client(), "get", "security/score", {"source_id": "src-a"})
        cached = _call(_client(), "get", "security/score/cached", {"source_id": "src-a"})

    assert score.json()["status"] == "pending" and "security_score" not in score.json()
    delay.assert_called_once_with(str(tmp_path), "src-a")
    assert cached.json()["status"] == "no_data" and cached.json().get("security_score") is None


def test_a_stored_score_that_names_the_source_is_served(tmp_path):
    mod = _mod()
    stored = {**_OTHER_SOURCE, "source_id": "src-a"}
    latest = AsyncMock(return_value={"result": stored, "completed_at": "2026-12-01T10:00:00+00:00"})
    with (
        patch.object(_shared(), "resolve_source_root", AsyncMock(return_value=tmp_path)),
        patch.object(mod, "get_latest_task_result", latest),
        patch.object(mod.run_security_analysis, "delay", MagicMock()) as delay,
    ):
        for route in ("security/score", "security/score/cached"):
            body = _call(_client(), "get", route, {"source_id": "src-a"}).json()
            assert (body["status"], body["security_score"], body["source_id"]) == ("success", 12, "src-a"), route
    delay.assert_not_called()


@pytest.mark.parametrize(
    "method,route", _SCORE_ROUTES[:2] + (("get", "security/score/cached"), ("get", "security/score/status/t"))
)
def test_a_score_is_read_and_produced_by_an_admin_only(method, route):
    """#17768: the stored result of a scan needs the role the scan needs."""
    from fastapi import HTTPException

    from auth_middleware import check_admin_permission

    def refuse():
        raise HTTPException(status_code=403, detail="admin only")

    mod, client = _mod(), _client()
    client.app.dependency_overrides[check_admin_permission] = refuse
    latest = AsyncMock(return_value={"result": {**_OTHER_SOURCE, "source_id": "src-a"}, "completed_at": None})
    with (
        patch.object(mod, "get_latest_task_result", latest),
        patch.object(mod.run_security_analysis, "delay", MagicMock()) as delay,
    ):
        response = _call(client, method, route, {"source_id": "src-a"})

    assert response.status_code == 403 and "security_score" not in response.text
    latest.assert_not_awaited()
    delay.assert_not_called()
