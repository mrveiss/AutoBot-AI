# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20402: an index root must belong to the authorised source; a root outside it is a 404, never indexed."""

import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import code_search as mod
from api.codebase_analytics.endpoints import shared
from api.schemas_code import CodeAnalyticsRequest, CodeSearchIndexRequest


@pytest.fixture
def source_root(tmp_path: Path):
    root = tmp_path / "source-a"
    (root / "pkg").mkdir(parents=True)
    (tmp_path / "source-b").mkdir()
    with patch.object(shared, "resolve_source_root", AsyncMock(return_value=root)):
        yield root


@pytest.mark.asyncio
async def test_a_root_outside_the_source_is_refused_with_the_not_found_404(source_root: Path) -> None:
    for outside in (source_root.parent / "source-b", source_root.parent, "/etc"):
        with pytest.raises(HTTPException) as refused:
            await shared.bind_root_to_source("src-a", str(outside))
        assert refused.value.status_code == 404
        assert refused.value.detail == "Code source not found"


@pytest.mark.asyncio
async def test_the_source_root_and_a_subdirectory_of_it_are_accepted(source_root: Path) -> None:
    real = os.path.realpath(source_root)
    assert await shared.bind_root_to_source("src-a", str(source_root)) == real
    assert await shared.bind_root_to_source("src-a", str(source_root / "pkg")) == os.path.join(real, "pkg")
    assert await shared.bind_root_to_source("src-a", "pkg") == os.path.join(real, "pkg")
    assert await shared.bind_root_to_source("src-a", "") == real  # no root: the source's own


@pytest.mark.asyncio
async def test_a_dotdot_or_symlink_escape_is_refused(source_root: Path) -> None:
    (source_root / "link").symlink_to(source_root.parent / "source-b")
    sibling_prefix = source_root.parent / "source-a-evil"
    sibling_prefix.mkdir()
    for escape in (f"{source_root}/pkg/../../source-b", f"{source_root}/link", "../source-b", str(sibling_prefix)):
        with pytest.raises(HTTPException) as refused:
            await shared.bind_root_to_source("src-a", escape)
        assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_a_source_without_a_checkout_is_the_same_404() -> None:
    with patch.object(shared, "resolve_source_root", AsyncMock(return_value=None)):
        with pytest.raises(HTTPException) as refused:
            await shared.bind_root_to_source("src-a", "/p")
    assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_a_null_byte_root_is_the_404_not_a_500(source_root: Path) -> None:
    for evil in ("pkg\x00/../../source-b", f"{source_root}\x00"):
        with pytest.raises(HTTPException) as refused:
            await shared.bind_root_to_source("src-a", evil)
        assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_a_registry_fault_is_a_503_not_a_404() -> None:
    from api.codebase_analytics.source_storage import RegistryUnavailable

    with patch.object(shared, "resolve_source_root", AsyncMock(side_effect=RegistryUnavailable("down"))):
        with pytest.raises(HTTPException) as refused:
            await shared.bind_root_to_source("src-a", "pkg")
    assert refused.value.status_code == 503


@pytest.mark.asyncio
async def test_the_index_route_refuses_before_indexing_and_indexes_the_bound_root(source_root: Path) -> None:
    indexed = AsyncMock(return_value={"status": "success", "indexed_files": 0, "execution_time": 0})
    with patch.object(mod, "authorize_source_access", AsyncMock()), patch.object(mod, "index_project", indexed):
        with pytest.raises(HTTPException) as refused:
            await mod.index_codebase(CodeSearchIndexRequest(root_path="/etc", source_id="src-a"), {"u": 1}, True)
        indexed.assert_not_called()
        assert refused.value.status_code == 404
        await mod.index_codebase(CodeSearchIndexRequest(root_path=str(source_root), source_id="src-a"), {"u": 1}, True)
    assert indexed.await_args.args[0] == os.path.realpath(source_root)


@pytest.mark.asyncio
async def test_the_analytics_routes_refuse_a_foreign_root_before_indexing(source_root: Path) -> None:
    indexed = AsyncMock()
    request = CodeAnalyticsRequest(root_path=str(source_root.parent / "source-b"), source_id="src-a")
    with patch.object(mod, "authorize_source_access", AsyncMock()), patch.object(mod, "index_project", indexed):
        for route in (mod.analyze_declarations, mod.find_code_duplicates):
            with pytest.raises(HTTPException) as refused:
                await route(request, {"u": 1})
            assert refused.value.status_code == 404
    indexed.assert_not_called()
