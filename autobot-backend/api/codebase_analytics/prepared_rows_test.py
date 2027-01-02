# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24627: the requests of one page read a completed run's findings once and look each file up once."""

import asyncio
import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from api.codebase_analytics import answer_timing, run_status, source_service
from api.codebase_analytics.endpoints import charts, report, shared, stats
from api.codebase_analytics.problem_query import ProblemCategory
from api.codebase_analytics.run_state_read_paths_21003_test import _RunStore
from autobot_shared.status_enums import Severity
from tests.fixtures.paged_collection import PagedCollection
from utils import chroma_shared_read

SOURCE = "src"
FILES = ("a.py", "b.py")
PER_FILE = 20


@pytest.fixture(autouse=True)
def _nothing_kept():
    chroma_shared_read._kept.clear()
    yield
    chroma_shared_read._kept.clear()


@pytest.fixture
def run_store():
    store = _RunStore()
    with (
        patch.object(run_status, "get_run_collection_async", AsyncMock(return_value=store)),
        patch.object(run_status, "_source_exists", AsyncMock(return_value=True)),
    ):
        yield store


def _row(path, line, category="code"):
    return {
        "type": "problem",
        "problem_type": "debug_code",
        "severity": Severity.LOW.value,
        "file_path": path,
        "file_category": category,
        "line_number": line,
        "source_id": SOURCE,
    }


class _Stored(PagedCollection):
    """The stored problem rows, with the id every real collection handle has."""

    id = "collection-1"

    def __init__(self, paths=FILES):
        rows = [_row(path, line) for path in paths for line in range(1, PER_FILE + 1)]
        super().__init__([(f"id{i}", row, "d") for i, row in enumerate(rows)], filter_where=False)


async def _complete_run(run_id):
    await run_status.record_run_started(SOURCE, run_id)
    await run_status.record_run_finished(SOURCE, run_id, run_status.STATUS_COMPLETED)


@contextmanager
def _page(collection, root):
    """The routes of one page over ``collection`` and ``root``; yields the paths looked up on disk."""
    looked_up = []
    real = shared._file_in_source

    def counting(path, base, real_base):
        looked_up.append(path)
        return real(path, base, real_base)

    with patch.object(shared, "_file_in_source", counting):
        with (
            patch.object(stats, "get_code_collection", return_value=collection),
            patch.object(charts, "get_code_collection", return_value=collection),
            patch.object(report, "get_code_collection", return_value=collection),
            patch.object(stats, "resolve_scan_root", new=AsyncMock(return_value=root)),
        ):
            yield looked_up


async def _problems(**kwargs):
    return json.loads((await stats.get_codebase_problems(source_id=SOURCE, **kwargs)).body)


async def _report(root):
    await run_status.run_response_fields(SOURCE)
    return await report._fetch_problems_from_chromadb(SOURCE, root)


def _sources_of(tmp_path):
    for name in FILES:
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    return tmp_path


@pytest.mark.asyncio
async def test_one_page_load_reads_once_and_looks_each_file_up_once(run_store, tmp_path):
    await _complete_run("run-1")
    root, collection = _sources_of(tmp_path), _Stored()
    with _page(collection, root) as looked_up:
        every, code, chart = await asyncio.gather(
            _problems(),
            _problems(file_category=ProblemCategory.CODE),
            charts.get_chart_data(source_id=SOURCE),
        )
        listed = await _report(root)

    total = len(FILES) * PER_FILE
    assert every["total_count"] == code["total_count"] == len(listed) == total
    assert json.loads(chart.body)["chart_data"]["summary"]["total_problems"] == total
    assert len(collection.calls) == 1
    assert sorted(looked_up) == sorted(FILES)


@pytest.mark.asyncio
async def test_a_new_run_is_read_and_checked_again(run_store, tmp_path):
    await _complete_run("run-1")
    root, collection = _sources_of(tmp_path), _Stored()
    with _page(collection, root) as looked_up:
        await _problems()
        await _complete_run("run-2")
        await asyncio.to_thread((root / "b.py").unlink)
        after = await _problems()

    assert {p["file_path"] for p in after["problems"]} == {"a.py"}
    assert len(collection.calls) == 2 and len(looked_up) == 4


@pytest.mark.asyncio
async def test_a_run_that_has_not_completed_keeps_nothing(run_store, tmp_path):
    await run_status.record_run_started(SOURCE, "run-1")
    collection = _Stored()
    with _page(collection, _sources_of(tmp_path)):
        await _problems()
        await _problems()

    assert len(collection.calls) == 2 and not chroma_shared_read._kept


@pytest.mark.asyncio
async def test_a_path_outside_the_source_is_dropped_also_through_a_link(run_store, tmp_path):
    root = tmp_path / "source"
    await asyncio.to_thread(root.mkdir)
    _sources_of(root)
    await asyncio.to_thread((tmp_path / "outside.py").write_text, "x = 1\n", encoding="utf-8")
    await asyncio.to_thread((root / "link.py").symlink_to, tmp_path / "outside.py")

    with _page(_Stored(("a.py", "link.py", "../outside.py", "missing.py")), root):
        body = await _problems()

    assert {p["file_path"] for p in body["problems"]} == {"a.py"}
    assert all(p["file_verified"] for p in body["problems"])


@pytest.mark.asyncio
async def test_removing_a_source_index_drops_its_kept_rows(run_store, tmp_path):
    await _complete_run("run-1")
    with _page(_Stored(), _sources_of(tmp_path)):
        await _problems()
    assert SOURCE in chroma_shared_read._kept

    with (
        patch("api.codebase_analytics.storage.get_existing_code_collection_async", AsyncMock(return_value=None)),
        patch("api.codebase_analytics.collection_retirement.purge_source_generations", AsyncMock()),
    ):
        assert await source_service._purge_source_index(SOURCE)

    assert SOURCE not in chroma_shared_read._kept


@pytest.mark.asyncio
async def test_the_problems_request_logs_its_parts_without_naming_the_source(run_store, tmp_path):
    with (
        _page(_Stored(), _sources_of(tmp_path)),
        patch.object(answer_timing, "SLOW_ANSWER_SECONDS", 0.0),
        patch.object(answer_timing.logger, "info") as info,
    ):
        await _problems()

    (line,) = info.call_args_list
    message, operation, read, work, encode, rows = line.args
    assert operation == "get_codebase_problems" and rows == len(FILES) * PER_FILE
    assert read > 0 and work > 0 and encode > 0
    assert SOURCE not in message % line.args[1:] and str(Path(tmp_path)) not in message % line.args[1:]
