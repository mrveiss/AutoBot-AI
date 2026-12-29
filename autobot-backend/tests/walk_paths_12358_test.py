# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The architecture and development-speedup routes stay inside the project and out of source checkouts (#12358)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.development_speedup_agent import DevelopmentSpeedupAgent
from api import dev_speedup_analysis, development_speedup
from api.analytics_architecture import ArchitectureAnalyzer
from autobot_shared.security.path_http import PATH_REFUSED_DETAIL
from tests._checkout_tree import build_checkout_tree

GET_ROUTES = ["analyze", "duplicates", "patterns", "imports", "dead-code", "refactoring", "quality", "recommendations"]


@pytest.fixture
def tree(tmp_path, monkeypatch):
    built = build_checkout_tree(tmp_path, monkeypatch)
    (built.project / "src" / "linked_private.py").symlink_to(built.private)
    return built


@pytest.fixture
def client(monkeypatch):
    for module in (development_speedup, dev_speedup_analysis):
        monkeypatch.setattr(module, "get_dev_speedup_agent", MagicMock(side_effect=AssertionError("reached")))
    for name in ("analyze_codebase", "find_duplicates"):
        monkeypatch.setattr(development_speedup, name, AsyncMock(side_effect=AssertionError("reached")))
    app = FastAPI()
    app.include_router(development_speedup.router)
    app.dependency_overrides[development_speedup.check_admin_permission] = lambda: True
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("route", GET_ROUTES)
def test_speedup_routes_refuse_a_checkout_and_anything_outside(tree, client, route):
    for path in [*tree.refused, str(tree.checkout)]:
        response = client.get(f"/{route}", params={"path": path})
        assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)


def test_speedup_post_analyze_refuses_a_checkout_and_anything_outside(tree, client):
    for path in tree.refused:
        response = client.post("/analyze", json={"root_path": path})
        assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)


@pytest.mark.asyncio
async def test_speedup_walk_from_the_project_root_leaves_checkouts_out(tree):
    agent = DevelopmentSpeedupAgent.__new__(DevelopmentSpeedupAgent)

    found = await agent._get_files_by_extension(str(tree.project), [".py"])

    assert found == [str(tree.allowed)]


@pytest.mark.asyncio
async def test_architecture_collects_a_project_path(tree):
    analyzer = ArchitectureAnalyzer(base_path=str(tree.project))

    assert await analyzer._collect_python_files(["src"]) == [str(tree.allowed)]


@pytest.mark.asyncio
async def test_architecture_skips_a_checkout_and_anything_outside(tree):
    analyzer = ArchitectureAnalyzer(base_path=str(tree.project))

    assert await analyzer._collect_python_files([*tree.refused, str(tree.checkout)]) == []
    assert await analyzer._collect_python_files([str(tree.project)]) == [str(tree.allowed)]
