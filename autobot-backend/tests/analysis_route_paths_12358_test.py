# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The anti-pattern and scan-file routes stay inside the project and out of source checkouts (#12358)."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import anti_pattern, code_intelligence
from autobot_shared.security.path_http import PATH_REFUSED_DETAIL
from code_analysis.src.anti_pattern_detector import AntiPatternDetector
from tests._checkout_tree import build_checkout_tree

ANTI_PATTERN_ROUTES = [
    "/analyze",
    "/god-classes",
    "/circular-dependencies",
    "/feature-envy",
    "/code-smells",
    "/dead-code",
    "/health-score",
]
SCAN_ROUTES = ["/scan-file", "/redis/scan-file", "/security/scan-file", "/performance/scan-file"]


@pytest.fixture
def tree(tmp_path, monkeypatch):
    built = build_checkout_tree(tmp_path, monkeypatch)
    (built.project / "src" / "linked_private.py").symlink_to(built.private)
    return built


@pytest.fixture
def detector(monkeypatch):
    """Stands in for the shared detector, so a refused request is seen to reach nothing."""
    double = MagicMock()
    double.analyze = AsyncMock(side_effect=RuntimeError("reached"))
    monkeypatch.setattr(anti_pattern, "_get_detector", AsyncMock(return_value=double))
    return double


@pytest.fixture
def anti_pattern_client():
    app = FastAPI()
    app.include_router(anti_pattern.router)
    app.dependency_overrides[anti_pattern.get_current_user] = lambda: {"username": "bob", "role": "user"}
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def scan_client(monkeypatch):
    monkeypatch.setattr(code_intelligence, "AntiPatternDetector", AntiPatternDetector)
    app = FastAPI()
    app.include_router(code_intelligence.router)
    app.dependency_overrides[code_intelligence.require_source_access] = lambda: None
    app.dependency_overrides[code_intelligence.check_admin_permission] = lambda: True
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("route", ANTI_PATTERN_ROUTES)
def test_anti_pattern_routes_refuse_a_checkout_and_anything_outside(tree, anti_pattern_client, detector, route):
    for path in [*tree.refused, str(tree.checkout)]:
        response = anti_pattern_client.post(route, json={"root_path": path})
        assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)
    detector.analyze.assert_not_awaited()


@pytest.mark.parametrize("pattern", ["../**/*.py", "/etc/*.py"])
def test_anti_pattern_routes_refuse_a_pattern_that_leaves_the_root(tree, anti_pattern_client, detector, pattern):
    body = {"root_path": str(tree.project), "patterns": [pattern]}

    assert anti_pattern_client.post("/analyze", json=body).json()["detail"] == PATH_REFUSED_DETAIL
    detector.analyze.assert_not_awaited()


def test_anti_pattern_route_passes_a_project_path_to_the_detector(tree, anti_pattern_client, detector):
    anti_pattern_client.post("/analyze", json={"root_path": str(tree.project / "src")})

    assert detector.analyze.await_args.kwargs["root_path"] == str(tree.project / "src")


@pytest.mark.parametrize("pattern", ["**/*.py", "../**/*.py", "../data/code-sources/*/*.py"])
@pytest.mark.asyncio
async def test_detector_reads_nothing_outside_its_root_or_in_a_checkout(tree, pattern):
    detector = AntiPatternDetector()

    await detector._parse_codebase(str(tree.project / "src"), ["**/*.py", pattern], [])

    read = {Path(module.file_path).name for module in detector.modules.values()}
    assert "allowed.py" in read
    assert not read & {"private.py", "linked_private.py", "outside.py"}


@pytest.mark.asyncio
async def test_detector_walk_from_the_project_root_leaves_checkouts_out(tree, monkeypatch):
    detector = AntiPatternDetector()
    walked = []
    monkeypatch.setattr(detector, "_index_importers", AsyncMock(side_effect=lambda files, _: walked.extend(files)))

    await detector._detect_unwired_trackers(str(tree.project))

    assert [path.name for path in walked] == ["allowed.py"]


@pytest.mark.parametrize("route", SCAN_ROUTES)
def test_scan_file_routes_refuse_alike_whether_or_not_the_file_exists(tree, scan_client, route):
    missing = [str(tree.checkout / "missing.py"), str(tree.project / "missing.py")]
    for path in [*tree.refused, *missing]:
        response = scan_client.post(route, json={"file_path": path})
        assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)


def test_quick_scan_reports_what_the_detector_found(tree, scan_client):
    target = tree.project / "src" / "wide.py"
    source = "class C:\n    def m(self, a, b, c, d, e, g, h, i, j):\n        return a\n\n\ndef f():\n    return 1\n"
    target.write_text(source, encoding="utf-8")

    response = scan_client.post("/scan-file", json={"file_path": str(target)})

    assert response.status_code == 200
    body = response.json()
    assert body["patterns"]
    found = len(body["patterns"])
    assert body["statistics"] == {"class_count": 1, "function_count": 1, "issues_found": found, "parsed": True}


def test_quick_scan_does_not_report_success_when_a_detector_fails(tree, scan_client, monkeypatch):
    failing = AsyncMock(side_effect=RuntimeError("detector failed"))
    monkeypatch.setattr(AntiPatternDetector, "_detect_long_methods", failing)

    body = scan_client.post("/scan-file", json={"file_path": str(tree.allowed)}).json()

    assert body["status"] == "analysis_error"
    assert (body["statistics"]["issues_found"], body["statistics"]["parsed"]) == (None, True)


def test_quick_scan_says_when_a_file_could_not_be_parsed(tree, scan_client):
    target = tree.project / "src" / "broken.py"
    target.write_text("def f(:\n", encoding="utf-8")

    body = scan_client.post("/scan-file", json={"file_path": str(target)}).json()

    assert body["status"] == "parse_error"
    assert (body["statistics"]["parsed"], body["statistics"]["issues_found"]) == (False, None)
