# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24627: declarations in pages, with the totals of the whole source, prepared off the event loop."""

import json
import threading
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.codebase_analytics import run_status
from api.codebase_analytics.endpoints import declarations
from tests.fixtures.paged_collection import PagedCollection
from utils import chroma_shared_read

# Stored out of order; (file, line, name) decides the order of the list.
ROWS = [
    {"type": kind, "name": name, "file_path": path, "start_line": str(line), "source_id": "s1"}
    for kind, name, path, line in [
        ("function", "f3", "b.py", 10),
        ("class", "C1", "a.py", 30),
        ("function", "f2", "a.py", 9),
        ("function", "f1", "a.py", 4),
        ("class", "C2", "b.py", 2),
    ]
]
IN_ORDER = ["f1", "f2", "C1", "C2", "f3"]


class _Stored(PagedCollection):
    """The stored rows, with a real handle's id; rows asked for by id come back in the store's order."""

    id = "collection-1"

    def __init__(self):
        super().__init__([(f"id{i}", row, "d") for i, row in enumerate(ROWS)])

    def _get(self, **kwargs):
        if "ids" not in kwargs:
            return super()._get(**kwargs)
        self.calls.append(kwargs)
        return self._shape([row for row in self.rows if row[0] in kwargs["ids"]], kwargs.get("include"))

    def reads(self):
        """The paged reads, and the id lists that were asked for."""
        return [c for c in self.calls if "ids" not in c], [c["ids"] for c in self.calls if "ids" in c]


def _run(status, run_id="run-1"):
    return {"run_id": run_id, "status": status, "partial": status != "completed"}


@pytest.fixture(autouse=True)
def _store():
    chroma_shared_read._kept.clear()
    chroma_shared_read._worked.clear()
    collection = _Stored()
    with (
        patch.object(declarations, "get_code_collection", return_value=collection),
        patch.object(run_status, "describe_run_state", AsyncMock(return_value=None)),
    ):
        yield collection
    chroma_shared_read._worked.clear()


@pytest.fixture
def completed_run():
    state = AsyncMock(return_value=_run("completed"))
    with patch.object(run_status, "describe_run_state", state):
        yield state


async def _ask(**kwargs):
    return json.loads((await declarations.get_code_declarations(source_id="s1", **kwargs)).body)


def _names(body):
    return [d["name"] for d in body["declarations"]]


@pytest.mark.asyncio
async def test_without_a_limit_the_list_is_complete_and_ordered():
    body = await _ask()

    assert _names(body) == IN_ORDER
    assert (body["total_count"], body["functions"], body["classes"], body["variables"]) == (5, 3, 2, 0)
    assert (body["returned_count"], body["next_offset"]) == (5, None)
    assert body["run_marker"].startswith("[]:")


@pytest.mark.asyncio
async def test_pages_follow_each_other_and_carry_the_totals_of_the_source():
    pages, offset = [], 0
    while offset is not None:
        pages.append(await _ask(limit=2, offset=offset))
        offset = pages[-1]["next_offset"]

    assert [_names(page) for page in pages] == [["f1", "f2"], ["C1", "C2"], ["f3"]]
    assert [page["next_offset"] for page in pages] == [2, 4, None]
    assert {(page["total_count"], page["functions"], page["classes"]) for page in pages} == {(5, 3, 2)}


@pytest.mark.asyncio
async def test_a_type_narrows_the_list_and_not_the_totals():
    body = await _ask(declaration_type="class", limit=1)

    assert (_names(body), body["next_offset"], body["returned_count"]) == (["C1"], 1, 1)
    assert (body["total_count"], body["functions"], body["classes"]) == (5, 3, 2)


@pytest.mark.asyncio
async def test_a_page_past_the_end_is_empty_and_the_source_stays_indexed():
    body = await _ask(limit=2, offset=10)

    assert (body["declarations"], body["next_offset"]) == ([], None)
    assert (body["status"], body["indexed"], body["total_count"]) == ("success", True, 5)


@pytest.mark.asyncio
async def test_ordering_cutting_and_encoding_run_in_the_analytics_pool():
    threads = {}

    def recorded(name, real):
        def record(*args, **kwargs):
            threads[name] = threading.current_thread().name
            return real(*args, **kwargs)

        return record

    with (
        patch.object(declarations, "_ordered_declarations", recorded("order", declarations._ordered_declarations)),
        patch.object(declarations, "_body", recorded("cut", declarations._body)),
        patch.object(run_status, "JSONResponse", recorded("encode", run_status.JSONResponse)),
    ):
        await _ask(limit=2)

    assert sorted(threads) == ["cut", "encode", "order"]
    assert all(name.startswith("analytics_") for name in threads.values())


@pytest.mark.asyncio
async def test_after_one_full_read_a_page_asks_the_store_for_its_ids_only(_store, completed_run):
    complete = await _ask()
    first = await _ask(limit=2)
    assert not chroma_shared_read._kept, "the declaration rows themselves are not kept"
    _store.calls.clear()

    second = await _ask(limit=2, offset=2)
    third = await _ask(limit=2, offset=4)

    paged, by_id = _store.reads()
    assert paged == [] and [len(ids) for ids in by_id] == [2, 1]
    assert _names(first) + _names(second) + _names(third) == _names(complete)
    assert {body["run_marker"] for body in (complete, first, second, third)} == {complete["run_marker"]}
    assert (second["total_count"], second["functions"], second["classes"]) == (5, 3, 2)


@pytest.mark.asyncio
async def test_a_new_run_reads_the_whole_list_again(_store, completed_run):
    first = await _ask(limit=2)
    completed_run.return_value = _run("completed", "run-2")
    _store.calls.clear()

    second = await _ask(limit=2, offset=2)

    assert len(_store.reads()[0]) == 1
    assert second["run_marker"] != first["run_marker"]


@pytest.mark.asyncio
async def test_a_run_that_has_not_completed_keeps_no_order(_store, completed_run):
    completed_run.return_value = _run("running")
    await _ask(limit=2)
    await _ask(limit=2, offset=2)

    assert len(_store.reads()[0]) == 2 and not chroma_shared_read._worked


@pytest.mark.asyncio
async def test_removing_the_source_rows_empties_the_kept_order(_store, completed_run):
    await _ask(limit=2)
    assert chroma_shared_read._worked
    chroma_shared_read.drop_kept_rows("s1")

    assert not chroma_shared_read._worked


@pytest.mark.asyncio
async def test_a_row_the_store_no_longer_holds_reads_again_and_shortens_no_page(_store, completed_run):
    first = await _ask(limit=2)
    _store.rows = [row for row in _store.rows if row[1]["name"] != "C1"]

    second = await _ask(limit=2, offset=2)

    assert _names(second) == ["C2", "f3"]
    assert second["total_count"] == 4 and second["run_marker"] != first["run_marker"]


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": declarations.DECLARATIONS_PAGE_MAX + 1}, {"offset": -1}])
def test_a_page_outside_its_bounds_is_refused(params):
    app = FastAPI()
    app.include_router(declarations.router)

    response = TestClient(app).get("/declarations", params={"source_id": "s1", **params})

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,reread", [("failed", 0), ("cancelled", 0), ("killed", 0), ("running", 1), ("abandoned", 1)]
)
async def test_pages_after_an_ended_run_reuse_the_first_read(_store, completed_run, status, reread):
    completed_run.return_value = _run(status)
    await _ask(limit=2)
    _store.calls.clear()

    await _ask(limit=2, offset=2)

    assert len(_store.reads()[0]) == reread
