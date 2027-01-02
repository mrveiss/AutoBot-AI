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


@pytest.fixture(autouse=True)
def _store():
    collection = PagedCollection([(f"id{i}", row, "d") for i, row in enumerate(ROWS)], filter_where=False)
    with (
        patch.object(declarations, "get_code_collection", return_value=collection),
        patch.object(run_status, "describe_run_state", AsyncMock(return_value=None)),
    ):
        yield collection


async def _ask(**kwargs):
    return json.loads((await declarations.get_code_declarations(source_id="s1", **kwargs)).body)


def _names(body):
    return [d["name"] for d in body["declarations"]]


@pytest.mark.asyncio
async def test_without_a_limit_the_list_is_complete_and_ordered():
    body = await _ask()

    assert _names(body) == IN_ORDER
    assert (body["total_count"], body["functions"], body["classes"], body["variables"]) == (5, 3, 2, 0)
    assert (body["returned_count"], body["next_offset"], body["run_marker"]) == (5, None, "[]")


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
        patch.object(declarations, "_page_of", recorded("cut", declarations._page_of)),
        patch.object(run_status, "JSONResponse", recorded("encode", run_status.JSONResponse)),
    ):
        await _ask(limit=2)

    assert sorted(threads) == ["cut", "encode", "order"]
    assert all(name.startswith("analytics_") for name in threads.values())


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": declarations.DECLARATIONS_PAGE_MAX + 1}, {"offset": -1}])
def test_a_page_outside_its_bounds_is_refused(params):
    app = FastAPI()
    app.include_router(declarations.router)

    response = TestClient(app).get("/declarations", params={"source_id": "s1", **params})

    assert response.status_code == 422
