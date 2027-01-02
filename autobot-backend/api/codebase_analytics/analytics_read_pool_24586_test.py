# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24586: the analytics routes read in the analytics pool, each source on its own."""

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics.endpoints import (
    charts,
    declarations,
    dependencies,
    duplicate_results,
    import_tree,
    indexing,
    report,
    stats,
)
from utils.io_executor import get_analytics_executor


class _Recording:
    """An empty collection that records each read's filter and thread."""

    def __init__(self, release: threading.Event | None = None):
        self.wheres: list[dict] = []
        self.threads: list[str] = []
        self.release = release

    def get(self, limit, offset, where=None, include=None):
        self.wheres.append(where)
        self.threads.append(threading.current_thread().name)
        if self.release is not None:
            assert self.release.wait(10), "the test never released the read"
        return {"ids": [], "metadatas": []}


async def _charts(collection, source_id):
    await charts._try_chromadb_aggregation(collection, {}, {}, {}, {}, source_id)


async def _duplicates(_collection, source_id):
    await duplicate_results._get_chromadb_fallback("failed", source_id)


async def _import_tree(_collection, source_id):
    await import_tree._load_import_tree_from_index(source_id)


async def _report(_collection, source_id):
    await report._fetch_problems_from_chromadb(source_id, Path("."))


def _open_for_every_route(monkeypatch, collection):
    """The routes that open the collection themselves get this one (patched once: the callers overlap)."""
    for module in (duplicate_results, import_tree, report):
        monkeypatch.setattr(module, "get_code_collection", lambda _source_id: collection)


ROUTE_READS = {
    "problems": lambda c, s: stats._fetch_problems_from_chromadb(c, None, s, Path(".")),
    "charts": _charts,
    "declarations": lambda c, s: declarations._complete_list(c, s, None, 0),
    "duplicates": _duplicates,
    "dependencies": lambda c, s: dependencies._load_modules_from_chromadb(c, {}, s),
    "import_tree": _import_tree,
    "report": _report,
}


def _source_clauses(where: dict) -> list:
    return [clause["source_id"] for clause in where["$and"] if "source_id" in clause]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ROUTE_READS)
async def test_every_full_read_runs_in_the_analytics_pool_and_names_its_source(route, monkeypatch):
    collection = _Recording()
    _open_for_every_route(monkeypatch, collection)
    await ROUTE_READS[route](collection, "src-a")

    assert collection.threads and all(name.startswith("analytics_") for name in collection.threads)
    assert [_source_clauses(where) for where in collection.wheres] == [["src-a"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ROUTE_READS)
async def test_two_sources_never_share_a_read(route, monkeypatch):
    release = threading.Event()
    collection = _Recording(release)
    _open_for_every_route(monkeypatch, collection)
    callers = [asyncio.create_task(ROUTE_READS[route](collection, source)) for source in ("src-a", "src-b")]
    await asyncio.wait_for(_until_read(collection, 2), 10)
    release.set()
    await asyncio.gather(*callers)

    assert sorted(_source_clauses(where)[0] for where in collection.wheres) == ["src-a", "src-b"]


async def _until_read(collection, count):
    """Give the loop turns until *count* reads have reached the collection."""
    while len(collection.wheres) < count:
        await asyncio.sleep(0)


def _hold_the_analytics_pool(release: threading.Event) -> list:
    """Occupy every analytics worker until *release* is set."""
    pool = get_analytics_executor()
    return [pool.submit(release.wait, 10) for _ in range(pool._max_workers)]


@pytest.mark.asyncio
async def test_two_overlapping_requests_for_the_problems_of_one_source_share_one_read():
    release = threading.Event()
    collection = _Recording(release)
    callers = [asyncio.create_task(ROUTE_READS["problems"](collection, "src-a")) for _ in range(2)]
    await asyncio.sleep(0)  # each caller joins before its first await
    await asyncio.wait_for(_until_read(collection, 1), 10)
    release.set()
    await asyncio.gather(*callers)

    assert len(collection.wheres) == 1


@pytest.mark.asyncio
async def test_index_current_answers_while_the_analytics_pool_is_full(monkeypatch):
    task = MagicMock()
    task.done.return_value = False
    monkeypatch.setattr(indexing, "_current_indexing_task_id", "t1")
    monkeypatch.setattr(indexing, "_active_tasks", {"t1": task})
    running = AsyncMock(return_value={"source_id": "src-a", "status": "running"})
    monkeypatch.setattr(indexing, "load_task_from_redis", running)
    release, collection = threading.Event(), _Recording()
    held = _hold_the_analytics_pool(release)
    queued = asyncio.create_task(ROUTE_READS["problems"](collection, "src-a"))
    try:
        response = await asyncio.wait_for(indexing.get_current_indexing_job(source_id="src-a"), 10)
        assert json.loads(response.body)["has_active_job"] is True
        assert collection.wheres == [], "the read is still waiting for an analytics worker"
    finally:
        release.set()
    await queued
    assert all(job.result() for job in held)
