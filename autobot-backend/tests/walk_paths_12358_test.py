# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The architecture and development-speedup routes stay inside the project and out of source checkouts (#12358)."""

import re
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents import npu_code_search_agent
from agents.development_speedup_agent import DevelopmentSpeedupAgent
from api import analytics_architecture, dev_speedup_analysis, development_speedup
from api.analytics_architecture import ArchitectureAnalyzer
from api.codebase_analytics.endpoints import environment, ownership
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


@pytest.fixture
def architecture_client(tree, monkeypatch):
    analyzer = ArchitectureAnalyzer(base_path=str(tree.project))
    monkeypatch.setattr(analytics_architecture, "get_analyzer", AsyncMock(return_value=analyzer))
    app = FastAPI()
    app.include_router(analytics_architecture.router)
    app.dependency_overrides[analytics_architecture.check_admin_permission] = lambda: True
    return TestClient(app, raise_server_exceptions=False)


def test_architecture_quick_scan_reads_project_files_only(tree, architecture_client):
    def analyzed(path):
        response = architecture_client.get("/quick-scan", params={"path": path})
        assert response.status_code == 200
        return response.json()["files_analyzed"]

    assert analyzed("src") == 1
    for path in [*tree.refused, str(tree.checkout), "src\x00"]:
        assert analyzed(path) == 0


@pytest.fixture
def indexer(tree, monkeypatch):
    """The indexing agent without its stores; it records the files it would index."""
    monkeypatch.setattr(npu_code_search_agent, "PROJECT_ALLOWED_ROOTS", (str(tree.project),))
    agent = npu_code_search_agent.NPUCodeSearchAgent.__new__(npu_code_search_agent.NPUCodeSearchAgent)
    agent.supported_extensions = {".py"}
    agent.logger = MagicMock()
    agent._index_file = AsyncMock()
    return agent


def _indexed(agent) -> list[str]:
    return sorted(call.args[0] for call in agent._index_file.await_args_list)


@pytest.mark.asyncio
async def test_indexing_the_project_follows_no_file_link_out_of_it(tree, indexer):
    await indexer._index_tree(str(tree.project), [], None)

    assert _indexed(indexer) == [str(tree.allowed)]


@pytest.mark.asyncio
async def test_indexing_a_source_from_its_own_root_finds_its_files(tree, indexer):
    await indexer._index_tree(str(tree.checkout), [], "src-a")

    assert _indexed(indexer) == [str(tree.private)]


@pytest.mark.asyncio
async def test_the_index_directory_action_refuses_a_checkout(tree, indexer):
    indexer.index_codebase = AsyncMock()

    encoded = str(tree.checkout).replace("code-sources", "code%2Dsources")
    for directory in (tree.checkout, tree.outside.parent, encoded):
        with pytest.raises(ValueError):
            await indexer.handle_index_directory(MagicMock(payload={"directory": str(directory)}))
    indexer.index_codebase.assert_not_awaited()


def _write_sources(files, link, target):
    for file in files:
        file.write_text("def f():\n    return 1\n", encoding="utf-8")
    link.symlink_to(target)


@pytest.mark.asyncio
async def test_indexing_takes_only_names_that_are_opened_as_found(tree, indexer):
    """``%`` and non-ASCII letters are ordinary; a name that reads back as another path is left out."""
    source = tree.project / "src"
    kept = [source / "100%.py", source / "mērs.py"]
    other = ["..", "data", "code-sources", "other", "private.py"]
    left_out = [source / "%2F".join(other), source / "\uff0f".join(other), source / "x%2Ey.py"]
    _write_sources([*kept, *left_out], source / "alias.py", source / "x%2Ey.py")

    await indexer._index_tree(str(tree.project), [], None)

    assert _indexed(indexer) == sorted(str(file) for file in [tree.allowed, *kept])


@pytest.mark.asyncio
async def test_the_index_directory_action_hands_on_the_resolved_directory(tree, indexer):
    indexer.index_codebase = AsyncMock()

    await indexer.handle_index_directory(MagicMock(payload={"directory": f"{tree.project}/src/../src"}))

    assert indexer.index_codebase.await_args.args[0] == str(tree.project / "src")


@pytest.mark.parametrize("validate", [environment._validate_env_path_security, ownership._validate_path_security])
def test_source_analysis_checks_the_path_it_opens(tree, validate):
    inside = tree.checkout / "a" / "b"
    inside.mkdir(parents=True)
    (tree.checkout / "a%2Fb").symlink_to(tree.outside.parent)

    assert validate(str(inside), str(tree.checkout)) is None
    assert validate(str(tree.checkout / "a%2Fb"), str(tree.checkout)).status_code == 400


async def _read_back(agent, root, name):
    """What each search reader, and the context reader with no root, returns for one indexed file."""
    entry = agent._build_file_index_data(name, "python", "", {}, str(root))
    element = {"file_path": name, "root_path": str(root), "line_number": 2}
    result = await agent._element_result(element, "functions", "f", None)
    return [
        await agent._search_file_exact(entry, "return", None),
        await agent._search_file_regex(entry, re.compile("return"), "return", None),
        await agent._search_file_semantic(entry, "return", ["return"], None),
        result.context_lines,
        await agent._get_file_context(str(root / name), 2),
    ]


@pytest.mark.asyncio
async def test_search_reads_an_indexed_file_only_while_it_is_still_that_file(tree, indexer):
    source = tree.project / "src"
    assert all(await _read_back(indexer, source, "allowed.py"))

    tree.allowed.unlink()
    tree.allowed.symlink_to(tree.private)

    assert not any(await _read_back(indexer, source, "allowed.py"))


@pytest.mark.asyncio
async def test_search_follows_a_link_inside_the_root_and_trusts_no_entry_without_one(tree, indexer):
    source = tree.project / "src"
    (source / "alias.py").symlink_to(tree.allowed)
    entry = indexer._build_file_index_data("alias.py", "python", "", {}, str(source))
    rootless = {"file_path": str(tree.allowed), "language": "python"}

    assert await indexer._search_file_exact(entry, "return", None)
    assert await indexer._search_file_exact(rootless, "return", None) == []
