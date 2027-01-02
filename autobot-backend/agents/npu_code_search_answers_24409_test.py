# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24409, #20973: what a search and an analysis answer from the index as it is now."""

import json
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents import npu_code_search_scan as scan_module
from agents.development_speedup_agent import DevelopmentSpeedupAgent
from agents.npu_code_search_agent import NpuCodeSearchResult
from agents.npu_code_search_scan import CodeIndexStale, count_names
from agents.npu_code_search_scan_test import _SHOP, _declarations, _lose_entries, _put, _write, indexer  # noqa: F401
from api import code_search as mod
from api.schemas_code import CodeAnalyticsRequest


@pytest.mark.asyncio
async def test_a_rebuild_drops_the_cached_searches(tmp_path, indexer):  # noqa: F811
    root = _write(tmp_path, "def old_name():\n    pass\n")
    await indexer.index_codebase(root, source_id="src-a")
    assert await indexer.search_code("old_name", "element", source_id="src-a")

    _write(tmp_path, "def new_name():\n    pass\n")
    await indexer.index_codebase(root, True, source_id="src-a")

    assert await indexer.search_code("old_name", "element", source_id="src-a") == []


@pytest.mark.asyncio
async def test_a_cached_search_over_lost_entries_is_refused(tmp_path, indexer):  # noqa: F811
    await indexer.index_codebase(_write(tmp_path, _SHOP), source_id="src-a")
    assert await indexer.search_code("Invoice", "exact", source_id="src-a")
    _lose_entries(indexer)

    with pytest.raises(CodeIndexStale):
        await indexer.search_code("Invoice", "exact", source_id="src-a")


@pytest.mark.asyncio
async def test_only_the_folders_own_entries_are_read(tmp_path, indexer):  # noqa: F811
    _put(tmp_path, "top.py", "total = 1\n")
    _put(tmp_path, "sub/inner.py", "total = 2\n")
    await indexer.index_codebase(str(tmp_path.resolve()), source_id="src-a")
    read, mget = [], indexer.redis_async_client.mget

    async def _spy(keys):
        read.extend(keys)
        return await mget(keys)

    indexer.redis_async_client.mget = _spy

    await count_names(indexer, "src-a", {"total"}, root=str(tmp_path.resolve() / "sub"))

    assert [key.rsplit("/", 1)[-1] for key in read] == ["inner.py"]


@pytest.mark.asyncio
async def test_the_declarations_answer_names_files_relative_to_the_project(tmp_path, indexer):  # noqa: F811
    body = await _declarations(indexer, _write(tmp_path, _SHOP))

    assert [item["files"] for item in body["declarations_by_type"]["classes"]] == [["shop.py"]]
    assert str(tmp_path.resolve()) not in json.dumps(body["declarations_by_type"])


def _hit(path: str) -> NpuCodeSearchResult:
    return NpuCodeSearchResult(path, "x", 1, 0.9, [], {})


@pytest.mark.asyncio
async def test_duplicates_keeps_to_the_folder_and_names_files_relative_to_the_project():
    """Better matches of other folders do not push the folder's own ones out; a name may be relative already."""
    others = [_hit(f"/p/ab/{number}.py") for number in range(20)]
    search = AsyncMock(return_value=[*others, _hit("/p/a/one.py"), _hit("a/two.py")])
    bound = AsyncMock(side_effect=lambda _source, root: f"/p/{root}" if root else "/p")
    with (
        patch.object(mod, "authorize_source_access", AsyncMock()),
        patch.object(mod, "bind_root_to_source", bound),
        patch.object(mod, "index_project", AsyncMock(return_value={"status": "success"})),
        patch.object(mod, "search_codebase", search),
    ):
        response = await mod.find_code_duplicates(CodeAnalyticsRequest(root_path="a", source_id="src-a"), {"u": 1})

    blocks = json.loads(response.body)["duplicate_candidates"][0]["similar_blocks"]
    assert [block["file_path"] for block in blocks] == ["a/one.py", "a/two.py"]
    assert search.await_args.kwargs["max_results"] > len(others)


def test_an_index_run_where_every_file_failed_is_not_a_success():
    result = {"status": "success", "indexed_files": 0, "errors": ["a.py: OSError"], "execution_time": 0.0}

    assert mod._index_response(result).status_code == 500


@pytest.mark.asyncio
async def test_a_report_that_cannot_be_cached_is_still_answered():
    agent = DevelopmentSpeedupAgent.__new__(DevelopmentSpeedupAgent)
    agent.logger, agent.redis_client = MagicMock(), MagicMock()
    agent.redis_client.setex.side_effect = ConnectionError("down")
    agent.analysis_cache_prefix, agent.cache_ttl = "test:", 60

    await agent._cache_analysis_report("/p", {"root_path": "/p"})

    agent.logger.warning.assert_called_once()


@pytest.mark.asyncio
async def test_the_files_are_looked_at_off_the_event_loop(tmp_path, indexer):  # noqa: F811
    await indexer.index_codebase(_write(tmp_path, _SHOP), source_id="src-a")
    on_loop, looked = threading.get_ident(), []

    def _recording(real):
        def _look(path):
            looked.append(threading.get_ident())
            return real(path)

        return _look

    with (
        patch.object(scan_module, "_gone", _recording(scan_module._gone)),
        patch.object(scan_module, "too_large", _recording(scan_module.too_large)),
    ):
        await count_names(indexer, "src-a", {"Invoice"})

    assert len(looked) == 2 and on_loop not in looked
