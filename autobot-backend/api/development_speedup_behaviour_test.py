# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for ``api.development_speedup`` (#22754, batch 173).

Replaces the ``inspect.getsource`` string assertions that ``TestBatch110TerminalCOMPLETE``
made about this router. The contract judged here is what a caller sees: the success shape
of each endpoint, the filters it applies, and the error envelope when its work raises --
a 500 whose ``detail`` is a fixed message that never echoes the internal exception.

The admin gate is covered by ``tests/api/test_router_auth_16375.py``; here the gate
dependencies are overridden so only the handlers are under test.
"""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from api import dev_speedup_analysis as analysis
from api import development_speedup as dev
from autobot_shared.security import path_validator
from autobot_shared.status_enums import Severity
from tests._behaviour_app import LEAK as _LEAK
from tests._behaviour_app import behaviour_client, build_app

_BASE = "/api/dev-speedup"

# (url, where the work happens, name, failure detail)
_SIMPLE = [
    ("/duplicates?path=src", "func", "find_duplicates", "Duplicate detection failed"),
    ("/patterns?path=src", "agent", "identify_code_patterns", "Pattern analysis failed"),
    ("/imports?path=src", "agent", "analyze_imports_and_dependencies", "Import analysis failed"),
    ("/dead-code?path=src", "agent", "detect_dead_code", "Dead code detection failed"),
    ("/refactoring?path=src", "agent", "find_refactoring_opportunities", "Refactoring analysis failed"),
    ("/quality?path=src", "agent", "analyze_code_quality_consistency", "Quality analysis failed"),
    ("/recommendations?path=src", "func", "analyze_codebase", "Recommendations failed"),
]
_ANALYSIS_TYPES = {
    "comprehensive": ("func", "analyze_codebase"),
    "duplicates": ("agent", "find_duplicate_code"),
    "patterns": ("agent", "identify_code_patterns"),
    "imports": ("agent", "analyze_imports_and_dependencies"),
    "dead_code": ("agent", "detect_dead_code"),
    "refactoring": ("agent", "find_refactoring_opportunities"),
    "quality": ("agent", "analyze_code_quality_consistency"),
}


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    """A project root that holds the folders the requests name."""
    root = tmp_path.resolve()
    for name in ("src", "s"):
        (root / name).mkdir()
    monkeypatch.setattr(path_validator, "project_root", lambda: root)
    monkeypatch.setattr(path_validator, "PROJECT_ALLOWED_ROOTS", (str(root),))
    return root


@pytest.fixture
def client() -> TestClient:
    overrides = {
        dev.check_admin_permission: lambda: None,
        dev.get_current_user: lambda: {"username": "root", "role": "admin"},
    }
    return behaviour_client(build_app(dev.router, _BASE, overrides))


@pytest.fixture
def agent() -> MagicMock:
    return MagicMock(min_duplicate_lines=5, duplicate_threshold=0.8, complexity_threshold=7.0)


def _stub(stack: ExitStack, agent: MagicMock, where: str, name: str, **mock_kwargs) -> AsyncMock:
    """Install an AsyncMock where the endpoint does its work; return it."""
    work = AsyncMock(**mock_kwargs)
    stack.enter_context(patch.object(dev, "get_dev_speedup_agent", return_value=agent))
    stack.enter_context(patch.object(analysis, "get_dev_speedup_agent", return_value=agent))
    if where == "agent":
        setattr(agent, name, work)
    else:
        stack.enter_context(patch.object(dev, name, work, create=True))
        stack.enter_context(patch.object(analysis, name, work, create=True))
    return work


def _get(client: TestClient, agent: MagicMock, url: str, where: str, name: str, **mock_kwargs):
    with ExitStack() as stack:
        work = _stub(stack, agent, where, name, **mock_kwargs)
        return client.get(_BASE + url), work


@pytest.mark.parametrize(("url", "where", "name", "detail"), _SIMPLE)
def test_a_raising_endpoint_returns_a_fixed_500_envelope(client, agent, url, where, name, detail) -> None:
    response, _ = _get(client, agent, url, where, name, side_effect=RuntimeError(_LEAK))

    assert response.status_code == 500
    assert response.json() == {"detail": detail}
    assert _LEAK not in response.text


@pytest.mark.parametrize(("url", "where", "name", "detail"), _SIMPLE)
def test_a_working_endpoint_returns_a_success_envelope(client, agent, project, url, where, name, detail) -> None:
    src = str(project / "src")
    response, work = _get(client, agent, url, where, name, return_value={"patterns": [], "recommendations": []})

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "success"
    assert body["root_path"] == src  # a relative folder starts at the project root, not the process directory
    work.assert_awaited_once_with(*((src, 5) if name == "find_duplicates" else (src,)))


@pytest.mark.parametrize(("analysis_type", "target"), sorted(_ANALYSIS_TYPES.items()))
def test_post_analyze_dispatches_every_analysis_type(client, agent, project, analysis_type, target) -> None:
    where, name = target
    with ExitStack() as stack:
        work = _stub(stack, agent, where, name, return_value={"ok": analysis_type})
        response = client.post(_BASE + "/analyze", json={"root_path": "src", "analysis_type": analysis_type})

    assert response.status_code == 200
    assert response.json() == {
        "analysis_type": analysis_type,
        "root_path": str(project / "src"),
        "results": {"ok": analysis_type},
        "status": "success",
    }
    work.assert_awaited_once_with(str(project / "src"))


@pytest.mark.parametrize("url", ["/duplicates", "/patterns", "/imports", "/dead-code", "/quality", "/analyze"])
def test_a_folder_that_does_not_exist_is_refused_not_analyzed(client, url) -> None:
    response = client.get(_BASE + url, params={"path": "no-such-folder"})

    assert (response.status_code, response.json()) == (400, {"detail": "There is no such folder"})


def test_post_analyze_failure_is_a_fixed_500_envelope(client, agent) -> None:
    with ExitStack() as stack:
        _stub(stack, agent, "func", "analyze_codebase", side_effect=RuntimeError(_LEAK))
        response = client.post(_BASE + "/analyze", json={"root_path": "src"})

    assert response.status_code == 500
    assert response.json() == {"detail": "Analysis failed"}
    assert _LEAK not in response.text


def test_post_analyze_without_a_root_path_is_a_422(client) -> None:
    assert client.post(_BASE + "/analyze", json={}).status_code == 422


def test_get_analyze_runs_the_requested_type(client, agent, project) -> None:
    response, work = _get(
        client, agent, "/analyze?path=src&type=dead_code", "agent", "detect_dead_code", return_value={"n": 1}
    )

    assert response.status_code == 200
    assert response.json()["analysis_type"] == "dead_code"
    work.assert_awaited_once_with(str(project / "src"))


def test_get_analyze_failure_is_a_fixed_500_envelope(client, agent) -> None:
    response, _ = _get(client, agent, "/analyze?path=src", "func", "analyze_codebase", side_effect=RuntimeError(_LEAK))

    assert response.status_code == 500
    assert response.json() == {"detail": "Analysis failed"}


@pytest.mark.parametrize("url", ["/duplicates", "/patterns", "/imports", "/dead-code", "/quality", "/analyze"])
def test_path_is_required(client, url) -> None:
    assert client.get(_BASE + url).status_code == 422


@pytest.mark.parametrize("url", ["/duplicates?path=s&min_lines=2", "/refactoring?path=s&min_complexity=0.5"])
def test_out_of_range_thresholds_are_a_422(client, url) -> None:
    assert client.get(_BASE + url).status_code == 422


def test_duplicates_passes_the_threshold_to_the_call_and_leaves_the_shared_agent_alone(client, agent) -> None:
    """The threshold is per call (#24409): setting it on the shared agent let two requests disturb each other."""
    seen = []

    async def _find(_path, min_lines):
        seen.append((min_lines, agent.min_duplicate_lines))
        return {"duplicates": []}

    response, _ = _get(client, agent, "/duplicates?path=src&min_lines=9", "func", "find_duplicates", side_effect=_find)

    assert response.json()["min_lines_threshold"] == 9
    assert seen == [(9, 5)]


def test_patterns_filter_keeps_only_matching_pattern_types(client, agent) -> None:
    found = {"patterns": [{"pattern_type": "TODO"}, {"pattern_type": "god_class"}], "total_patterns": 2}
    response, _ = _get(
        client, agent, "/patterns?path=src&pattern_type=todo", "agent", "identify_code_patterns", return_value=found
    )

    results = response.json()["results"]
    assert results["patterns"] == [{"pattern_type": "TODO"}]
    assert results["total_patterns"] == 1
    assert response.json()["pattern_filter"] == "todo"


@pytest.mark.parametrize(("flag", "kept"), [("true", True), ("false", False)])
def test_imports_show_unused_controls_the_unused_list(client, agent, flag, kept) -> None:
    found = {"potential_unused_imports": ["os"], "total": 1}
    response, _ = _get(
        client,
        agent,
        f"/imports?path=src&show_unused={flag}",
        "agent",
        "analyze_imports_and_dependencies",
        return_value=found,
    )

    assert ("potential_unused_imports" in response.json()["results"]) is kept
    assert response.json()["show_unused"] is kept


def test_refactoring_filters_by_minimum_complexity(client, agent) -> None:
    found = {"refactoring_opportunities": [{"complexity_score": 3}, {"complexity_score": 8}]}
    response, _ = _get(
        client,
        agent,
        "/refactoring?path=src&min_complexity=5",
        "agent",
        "find_refactoring_opportunities",
        return_value=found,
    )

    results = response.json()["results"]
    assert results["refactoring_opportunities"] == [{"complexity_score": 8}]
    assert results["total_opportunities"] == 1
    assert results["filtered_by_complexity"] == 5.0


def test_quality_filters_by_severity(client, agent) -> None:
    high, low = Severity.HIGH.value, Severity.LOW.value
    found = {"quality_issues": [{"severity": low}, {"severity": high}]}
    response, _ = _get(
        client,
        agent,
        f"/quality?path=src&severity={high}",
        "agent",
        "analyze_code_quality_consistency",
        return_value=found,
    )

    results = response.json()["results"]
    assert results["quality_issues"] == [{"severity": high}]
    assert results["total_issues"] == 1
    assert results["filtered_by_severity"] == high


def test_recommendations_report_metrics_health_and_top_three_actions(client, agent) -> None:
    found = {
        "recommendations": ["a", "b", "c", "d"],
        "duplicate_code": {"total_duplicates": 2, "potential_savings": {"lines_of_code": 40}},
        "code_patterns": {"high_priority_issues": 1},
        "import_analysis": {"potential_unused_imports": ["os", "sys"]},
        "refactoring_opportunities": {"total_opportunities": 3},
        "quality_issues": {"total_issues": 4},
    }
    response, _ = _get(client, agent, "/recommendations?path=src", "func", "analyze_codebase", return_value=found)

    body = response.json()
    assert body["metrics"] == {
        "duplicate_savings": 40,
        "technical_debt_items": 1,
        "unused_imports": 2,
        "refactoring_opportunities": 3,
        "quality_issues": 4,
    }
    assert body["health_score"] == 100 - (2 + 1 + 2 + 3 + 4) * 2
    assert body["priority_actions"] == ["a", "b", "c"]
    assert body["recommendations"] == ["a", "b", "c", "d"]


def _status_response(client, agent, *, side_effect=None):
    search = MagicMock(get_index_status=AsyncMock(return_value={"npu_available": True}, side_effect=side_effect))
    with (
        patch.object(dev, "authorize_source_access", AsyncMock()),
        patch.object(dev, "get_dev_speedup_agent", return_value=agent),
        patch("agents.npu_code_search_agent.get_npu_code_search", return_value=search),
    ):
        return client.get(_BASE + "/status?source_id=src-a")


def test_status_reports_capabilities_index_and_thresholds(client, agent) -> None:
    body = _status_response(client, agent).json()

    assert body["status"] == "operational"
    assert body["capabilities"]["npu_acceleration"] is True
    assert body["capabilities"]["redis_indexing"] is True
    assert body["capabilities"]["analysis_types"] == list(_ANALYSIS_TYPES)
    assert "python" in body["capabilities"]["supported_languages"]
    assert body["search_index"] == {"npu_available": True}
    assert body["thresholds"] == {
        "duplicate_similarity": 0.8,
        "min_duplicate_lines": 5,
        "complexity_threshold": 7.0,
    }


def test_status_failure_is_a_fixed_500_envelope(client, agent) -> None:
    response = _status_response(client, agent, side_effect=RuntimeError(_LEAK))

    assert response.status_code == 500
    assert response.json() == {"detail": "Status check failed"}
    assert _LEAK not in response.text


def test_status_without_a_source_id_is_a_422(client) -> None:
    assert client.get(_BASE + "/status").status_code == 422


def test_examples_describe_the_usage_workflow(client) -> None:
    response = client.get(_BASE + "/examples")

    body = response.json()
    assert response.status_code == 200
    assert set(body["examples"]) == {
        "comprehensive_analysis",
        "duplicate_detection",
        "pattern_analysis",
        "quick_recommendations",
    }
    assert body["typical_workflow"]
    assert body["performance_tips"]


def test_a_failure_outside_a_handlers_try_gets_the_decorators_envelope(client) -> None:
    """`@with_error_handling` is applied: a non-HTTP failure that no handler `try` sees is converted.

    `get_analysis_examples` has no `try`; making the response build raise reaches only the
    decorator. Its envelope carries the category, the operation and the `DEVELOPMENT_SPEEDUP` code
    prefix -- the metadata the removed `*_simple_pattern` source assertions pinned.
    """
    with patch.object(dev, "JSONResponse", side_effect=RuntimeError(_LEAK)):
        response = client.get(_BASE + "/examples")

    error = response.json()["detail"]["error"]
    assert response.status_code == 500
    assert error["category"] == dev.ErrorCategory.SERVER_ERROR.value
    assert error["code"].startswith("DEVELOPMENT_SPEEDUP_")
    assert error["details"]["operation"] == "get_analysis_examples"
    assert _LEAK not in response.text


@pytest.mark.parametrize(
    ("method", "url", "body", "detail"),
    [
        (
            "post",
            "/analyze",
            {"root_path": "src", "analysis_type": "bogus"},
            f"Invalid analysis_type. Must be one of: {dev.VALID_ANALYSIS_TYPES}",
        ),
        (
            "get",
            "/analyze?path=src&type=bogus",
            None,
            f"Invalid analysis_type. Must be one of: {dev.VALID_ANALYSIS_TYPES}",
        ),
        (
            "get",
            "/quality?path=src&severity=bogus",
            None,
            f"Invalid severity. Must be one of: {sorted(dev._VALID_SEVERITIES)}",
        ),
    ],
)
def test_an_invalid_choice_is_a_fixed_400_not_a_500(client, agent, method, url, body, detail) -> None:
    with ExitStack() as stack:
        stack.enter_context(patch.object(dev, "get_dev_speedup_agent", return_value=agent))
        stack.enter_context(patch.object(analysis, "get_dev_speedup_agent", return_value=agent))
        response = client.post(_BASE + url, json=body) if method == "post" else client.get(_BASE + url)

    assert response.status_code == 400
    assert response.json() == {"detail": detail}
