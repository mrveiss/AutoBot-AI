# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24586: overlapping full reads share one read, which stops once nobody waits for it."""

import asyncio
import threading

import pytest
from fastapi import HTTPException

from autobot_shared.error_boundaries import bounded
from utils import chroma_paging, chroma_shared_read
from utils.chroma_shared_read import read_rows_shared

WHERE = {"$and": [{"type": "problem"}, {"source_id": "s1"}]}
PAGE = 500
ROWS = 1200  # three pages
ALL_PAGES = [0, 500, 1000]


@pytest.fixture(autouse=True)
def _pages(monkeypatch):
    """The reader takes the configured page size when it is called."""
    monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", PAGE)


class _Gated:
    """A collection whose reads wait for ``release``, so a test decides what happens while one runs."""

    def __init__(self, collection_id="c1", fail_first=False):
        self.id = collection_id
        self.fail_first = fail_first
        self.offsets: list[int] = []
        self.threads: list[str] = []
        self.entered, self.release = threading.Event(), threading.Event()

    def get(self, limit, offset, where=None, include=None):
        self.offsets.append(offset)
        self.threads.append(threading.current_thread().name)
        self.entered.set()
        assert self.release.wait(10), "the test never released the read"
        if self.fail_first and len(self.offsets) == 1:
            raise ConnectionError("store down")
        ids = [f"id{i}" for i in range(offset, min(offset + limit, ROWS))]
        return {"ids": ids, "metadatas": [{"n": i} for i in ids]}


async def _waiting(collection, count=1, where=WHERE):
    """*count* callers of one read, all joined, with the first page under way."""
    callers = [asyncio.create_task(read_rows_shared(collection, where)) for _ in range(count)]
    await asyncio.sleep(0)  # each caller joins before its first await
    assert await asyncio.to_thread(collection.entered.wait, 10)
    return callers


async def _finished(collection):
    """Let the read go on and wait until no shared read is left running."""
    running = chroma_shared_read._flight.unfinished()
    collection.release.set()
    if running:
        await asyncio.wait(running)


@pytest.mark.asyncio
async def test_overlapping_requests_share_one_read_in_the_analytics_pool():
    collection = _Gated()
    callers = await _waiting(collection, 2)
    collection.release.set()
    first, second = await asyncio.gather(*callers)

    assert first is second and len(first["ids"]) == ROWS
    assert collection.offsets == ALL_PAGES
    assert all(name.startswith("analytics_") for name in collection.threads)


@pytest.mark.asyncio
async def test_one_waiter_leaving_does_not_stop_the_read_for_the_other():
    collection = _Gated()
    leaver, stayer = await _waiting(collection, 2)
    leaver.cancel()
    await asyncio.wait([leaver])
    collection.release.set()

    assert len((await stayer)["metadatas"]) == ROWS
    assert collection.offsets == ALL_PAGES


@pytest.mark.asyncio
async def test_a_read_nobody_waits_for_stops_before_its_next_page():
    collection = _Gated()
    callers = await _waiting(collection, 2)
    for caller in callers:
        caller.cancel()
    await asyncio.wait(callers)
    await _finished(collection)

    assert collection.offsets == [0]


@pytest.mark.asyncio
async def test_a_request_that_ran_into_its_limit_stops_the_read():
    collection = _Gated()

    @bounded(0.05)
    async def route():
        return await read_rows_shared(collection, WHERE)

    with pytest.raises(HTTPException) as caught:
        await route()
    await _finished(collection)

    assert caught.value.status_code == 504
    assert collection.offsets in ([], [0]), "no page is read after the one under way at the limit"


@pytest.mark.asyncio
async def test_a_caller_after_a_stopped_read_starts_its_own():
    collection = _Gated()
    (leaver,) = await _waiting(collection)
    leaver.cancel()
    await asyncio.wait([leaver])
    (later,) = await _waiting(collection)  # the stopped read may still be in its first page
    collection.release.set()

    assert len((await later)["ids"]) == ROWS


@pytest.mark.asyncio
async def test_an_error_reaches_every_waiter_and_is_not_kept():
    collection = _Gated(fail_first=True)
    callers = await _waiting(collection, 2)
    collection.release.set()
    errors = await asyncio.gather(*callers, return_exceptions=True)

    assert [type(error) for error in errors] == [ConnectionError, ConnectionError]
    assert len((await read_rows_shared(collection, WHERE))["ids"]) == ROWS


@pytest.mark.asyncio
async def test_a_finished_read_is_not_cached():
    collection = _Gated()
    collection.release.set()
    await read_rows_shared(collection, WHERE)
    await read_rows_shared(collection, WHERE)

    assert collection.offsets == ALL_PAGES * 2


@pytest.mark.asyncio
async def test_a_waiter_cannot_change_what_another_reads():
    collection = _Gated()
    collection.release.set()
    rows = await read_rows_shared(collection, WHERE)

    with pytest.raises(TypeError):
        rows["metadatas"] = ()
    with pytest.raises(TypeError):
        rows["metadatas"][0]["n"] = "changed"
    with pytest.raises(AttributeError):
        rows["ids"].append("x")


@pytest.mark.asyncio
async def test_different_filters_and_collections_never_share_a_read():
    collection, other = _Gated("c1"), _Gated("c2")
    second_source = {"$and": [{"type": "problem"}, {"source_id": "s2"}]}
    callers = await _waiting(collection) + await _waiting(collection, where=second_source) + await _waiting(other)
    collection.release.set()
    other.release.set()
    results = await asyncio.gather(*callers)

    assert len({id(result) for result in results}) == 3
    assert sorted(collection.offsets) == sorted(ALL_PAGES * 2) and other.offsets == ALL_PAGES


@pytest.mark.asyncio
async def test_two_handles_of_one_collection_share_a_read():
    first_handle, second_handle = _Gated("c1"), _Gated("c1")
    first = await _waiting(first_handle)
    second = asyncio.create_task(read_rows_shared(second_handle, WHERE))
    await asyncio.sleep(0)
    first_handle.release.set()

    assert await second is await first[0]
    assert second_handle.offsets == []
