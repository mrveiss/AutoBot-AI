# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for trigger_auto_index_if_unindexed (Issue #12364) and bind_root_to_source (Issue #20402).

Converged analytics panels fall back to a live filesystem walk only when the
indexed store has no data for a source yet; that fallback must also kick off
a background index job so subsequent requests are served from the index
without a manual "Run indexing first" step.
"""

import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import code_search as mod
from api.codebase_analytics.endpoints import shared
from api.codebase_analytics.endpoints import sources as sources_ep
from api.schemas_code import CodeAnalyticsRequest, CodeSearchIndexRequest
from code_sources import source_access


class TestTriggerAutoIndexIfUnindexed:
    def setup_method(self):
        shared._auto_index_inflight.clear()

    async def test_noop_when_source_id_falsy(self):
        with patch("code_sources.source_storage.get_source", AsyncMock()) as get_source:
            await shared.trigger_auto_index_if_unindexed(None)
        get_source.assert_not_called()

    async def test_noop_when_source_unresolvable(self):
        with patch("code_sources.source_storage.get_source", AsyncMock(return_value=None)):
            await shared.trigger_auto_index_if_unindexed("missing-source")
        # Still marked in-flight so a burst of requests for the same
        # unresolvable source doesn't repeatedly hit get_source.
        assert "missing-source" in shared._auto_index_inflight

    async def test_triggers_indexing_for_resolvable_source(self):
        fake_source = AsyncMock()
        fake_source.clone_path = "/tmp/some/clone"

        trigger_mock = AsyncMock()
        with (
            patch("code_sources.source_storage.get_source", AsyncMock(return_value=fake_source)),
            patch.object(sources_ep, "_trigger_indexing", trigger_mock),
        ):
            await shared.trigger_auto_index_if_unindexed("src-A")

        trigger_mock.assert_awaited_once_with(fake_source)

    async def test_second_call_for_same_source_is_a_noop(self):
        """Concurrent panel requests against an unindexed source must fire
        exactly one background job, not one per request."""
        fake_source = AsyncMock()
        fake_source.clone_path = "/tmp/some/clone"

        trigger_mock = AsyncMock()
        with (
            patch("code_sources.source_storage.get_source", AsyncMock(return_value=fake_source)),
            patch.object(sources_ep, "_trigger_indexing", trigger_mock),
        ):
            await shared.trigger_auto_index_if_unindexed("src-B")
            await shared.trigger_auto_index_if_unindexed("src-B")

        trigger_mock.assert_awaited_once()

    async def test_two_sources_each_trigger_independently(self):
        fake_source = AsyncMock()
        fake_source.clone_path = "/tmp/some/clone"

        trigger_mock = AsyncMock()
        with (
            patch("code_sources.source_storage.get_source", AsyncMock(return_value=fake_source)),
            patch.object(sources_ep, "_trigger_indexing", trigger_mock),
        ):
            await shared.trigger_auto_index_if_unindexed("src-C")
            await shared.trigger_auto_index_if_unindexed("src-D")

        assert trigger_mock.await_count == 2


# --- #20402: an index root must belong to the authorised source ---


@pytest.fixture
def source_root(tmp_path: Path):
    root = tmp_path / "source-a"
    (root / "pkg").mkdir(parents=True)
    (tmp_path / "source-b").mkdir()
    with patch.object(source_access, "resolve_source_root", AsyncMock(return_value=root)):
        yield root


@pytest.mark.asyncio
async def test_20402_a_root_outside_the_source_is_refused_with_the_not_found_404(source_root: Path) -> None:
    for outside in (source_root.parent / "source-b", source_root.parent, "/etc"):
        with pytest.raises(HTTPException) as refused:
            await source_access.bind_root_to_source("src-a", str(outside))
        assert refused.value.status_code == 404
        assert refused.value.detail == "Code source not found"


@pytest.mark.asyncio
async def test_20402_the_source_root_and_a_subdirectory_of_it_are_accepted(source_root: Path) -> None:
    real = os.path.realpath(source_root)
    assert await source_access.bind_root_to_source("src-a", str(source_root)) == real
    assert await source_access.bind_root_to_source("src-a", str(source_root / "pkg")) == os.path.join(real, "pkg")
    assert await source_access.bind_root_to_source("src-a", "pkg") == os.path.join(real, "pkg")
    assert await source_access.bind_root_to_source("src-a", "") == real  # no root: the source's own


@pytest.mark.asyncio
async def test_20402_a_dotdot_or_symlink_escape_is_refused(source_root: Path) -> None:
    (source_root / "link").symlink_to(source_root.parent / "source-b")
    sibling_prefix = source_root.parent / "source-a-evil"
    sibling_prefix.mkdir()
    for escape in (f"{source_root}/pkg/../../source-b", f"{source_root}/link", "../source-b", str(sibling_prefix)):
        with pytest.raises(HTTPException) as refused:
            await source_access.bind_root_to_source("src-a", escape)
        assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_20402_a_source_without_a_checkout_is_the_same_404() -> None:
    with patch.object(source_access, "resolve_source_root", AsyncMock(return_value=None)):
        with pytest.raises(HTTPException) as refused:
            await source_access.bind_root_to_source("src-a", "/p")
    assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_20402_a_source_whose_checkout_directory_is_gone_is_the_same_404(tmp_path: Path) -> None:
    gone = tmp_path / "deleted-checkout"
    with patch.object(source_access, "resolve_source_root", AsyncMock(return_value=gone)):
        for root in ("", str(gone), "pkg"):
            with pytest.raises(HTTPException) as refused:
                await source_access.bind_root_to_source("src-a", root)
            assert refused.value.status_code == 404
            assert refused.value.detail == "Code source not found"


@pytest.mark.asyncio
async def test_20402_a_null_byte_root_is_the_404_not_a_500(source_root: Path) -> None:
    for evil in ("pkg\x00/../../source-b", f"{source_root}\x00"):
        with pytest.raises(HTTPException) as refused:
            await source_access.bind_root_to_source("src-a", evil)
        assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_20402_a_registry_fault_is_a_503_not_a_404() -> None:
    from code_sources.source_storage import RegistryUnavailable

    with patch.object(source_access, "resolve_source_root", AsyncMock(side_effect=RegistryUnavailable("down"))):
        with pytest.raises(HTTPException) as refused:
            await source_access.bind_root_to_source("src-a", "pkg")
    assert refused.value.status_code == 503


@pytest.mark.asyncio
async def test_20402_the_index_route_refuses_before_indexing_and_indexes_the_bound_root(source_root: Path) -> None:
    indexed = AsyncMock(return_value={"status": "success", "indexed_files": 0, "execution_time": 0})
    with patch.object(mod, "authorize_source_access", AsyncMock()), patch.object(mod, "index_project", indexed):
        with pytest.raises(HTTPException) as refused:
            await mod.index_codebase(CodeSearchIndexRequest(root_path="/etc", source_id="src-a"), {"u": 1}, True)
        indexed.assert_not_called()
        assert refused.value.status_code == 404
        await mod.index_codebase(CodeSearchIndexRequest(root_path=str(source_root), source_id="src-a"), {"u": 1}, True)
    assert indexed.await_args.args[0] == os.path.realpath(source_root)


@pytest.mark.asyncio
async def test_20402_the_analytics_routes_refuse_a_foreign_root_before_indexing(source_root: Path) -> None:
    indexed = AsyncMock()
    request = CodeAnalyticsRequest(root_path=str(source_root.parent / "source-b"), source_id="src-a")
    with patch.object(mod, "authorize_source_access", AsyncMock()), patch.object(mod, "index_project", indexed):
        for route in (mod.analyze_declarations, mod.find_code_duplicates):
            with pytest.raises(HTTPException) as refused:
                await route(request, {"u": 1})
            assert refused.value.status_code == 404
    indexed.assert_not_called()


@pytest.mark.asyncio
async def test_20402_refactor_suggestions_keep_the_refusal_a_404_not_a_500(source_root: Path) -> None:
    indexed = AsyncMock()
    request = CodeAnalyticsRequest(root_path=str(source_root.parent / "source-b"), source_id="src-a")
    with patch.object(mod, "authorize_source_access", AsyncMock()), patch.object(mod, "index_project", indexed):
        with pytest.raises(HTTPException) as refused:
            await mod.get_refactor_suggestions(request, {"u": 1})
    assert refused.value.status_code == 404
    indexed.assert_not_called()
