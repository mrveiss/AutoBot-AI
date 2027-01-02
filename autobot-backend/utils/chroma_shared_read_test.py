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
from knowledge.backends.chromadb_adapter import ChromaDBCollection
from utils import chroma_paging, chroma_shared_read
from utils.chroma_shared_read import read_rows_shared, worked_out_shared

WHERE = {"$and": [{"type": "problem"}, {"source_id": "s1"}]}
PAGE = 500
ROWS = 1200  # three pages
ALL_PAGES = [0, 500, 1000]
SEEN = "run-1 running"


@pytest.fixture(autouse=True)
def _pages(monkeypatch):
    """The reader takes the configured page size when it is called."""
    monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", PAGE)


class _Gated:
    """A collection whose reads wait for ``release``, so a test decides what happens while one runs."""

    def __init__(self, collection_id="c1", fail_first=False):
        self.id = collection_id
        self.fail_first = fail_first
        self.written = "before"
        self.offsets: list[int] = []
        self.threads: list[str] = []
        self.entered, self.release = threading.Event(), threading.Event()

    def get(self, limit, offset, where=None, include=None):
        self.offsets.append(offset)
        self.threads.append(threading.current_thread().name)
        written = self.written  # what the store holds when the page is asked for
        self.entered.set()
        assert self.release.wait(10), "the test never released the read"
        if self.fail_first and len(self.offsets) == 1:
            raise ConnectionError("store down")
        ids = [f"id{i}" for i in range(offset, min(offset + limit, ROWS))]
        return {"ids": ids, "metadatas": [{"n": i, "written": written} for i in ids]}


async def _waiting(collection, count=1, where=WHERE, seen=SEEN):
    """*count* callers of one read, all joined, with the first page under way."""
    callers = [asyncio.create_task(read_rows_shared(collection, where, seen=seen)) for _ in range(count)]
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
        return await read_rows_shared(collection, WHERE, seen=SEEN)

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
    assert len((await read_rows_shared(collection, WHERE, seen=SEEN))["ids"]) == ROWS


@pytest.mark.asyncio
async def test_a_finished_read_is_not_cached():
    collection = _Gated()
    collection.release.set()
    await read_rows_shared(collection, WHERE, seen=SEEN)
    await read_rows_shared(collection, WHERE, seen=SEEN)

    assert collection.offsets == ALL_PAGES * 2


@pytest.mark.asyncio
async def test_a_waiter_cannot_change_what_another_reads():
    collection = _Gated()
    collection.release.set()
    rows = await read_rows_shared(collection, WHERE, seen=SEEN)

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
    second = asyncio.create_task(read_rows_shared(second_handle, WHERE, seen=SEEN))
    await asyncio.sleep(0)
    first_handle.release.set()

    assert await second is await first[0]
    assert second_handle.offsets == []


@pytest.mark.asyncio
async def test_two_adapter_handles_of_one_raw_collection_share_a_read():
    raw = _Gated("c1")
    first = asyncio.create_task(read_rows_shared(ChromaDBCollection(raw), WHERE, seen=SEEN))
    await asyncio.sleep(0)
    assert await asyncio.to_thread(raw.entered.wait, 10)
    second = asyncio.create_task(read_rows_shared(ChromaDBCollection(raw), WHERE, seen=SEEN))
    await asyncio.sleep(0)
    raw.release.set()

    assert await second is await first
    assert raw.offsets == ALL_PAGES


@pytest.mark.asyncio
async def test_adapter_handles_of_two_raw_collections_do_not_share_a_read():
    raw, other = _Gated("c1"), _Gated("c2")
    raw.release.set()
    other.release.set()
    first, second = await asyncio.gather(
        read_rows_shared(ChromaDBCollection(raw), WHERE, seen=SEEN),
        read_rows_shared(ChromaDBCollection(other), WHERE, seen=SEEN),
    )

    assert first is not second
    assert raw.offsets == ALL_PAGES and other.offsets == ALL_PAGES


@pytest.mark.asyncio
async def test_a_caller_that_saw_another_state_gets_rows_read_after_it_asked():
    collection = _Gated()
    (earlier,) = await _waiting(collection)
    collection.written = "after"
    later = asyncio.create_task(read_rows_shared(collection, WHERE, seen="run-1 completed"))
    await asyncio.sleep(0)
    collection.release.set()

    assert {row["written"] for row in (await later)["metadatas"]} == {"after"}
    assert (await earlier)["metadatas"][0]["written"] == "before"


# --- rows kept for a slot, and what is worked out from them (#24627) ------------------------------------------


@pytest.fixture(autouse=True)
def _nothing_kept():
    chroma_shared_read._kept.clear()
    chroma_shared_read._worked.clear()
    yield
    chroma_shared_read._kept.clear()
    chroma_shared_read._worked.clear()


def _open(collection_id="c1", fail_first=False):
    collection = _Gated(collection_id, fail_first)
    collection.release.set()
    return collection


def _kept_read(collection, slot="s1", seen=SEEN):
    return read_rows_shared(collection, WHERE, seen=seen, keep_for=slot)


@pytest.mark.asyncio
async def test_kept_rows_answer_a_later_caller_that_saw_the_same_state():
    collection = _open()
    first = await _kept_read(collection)

    assert await _kept_read(collection) is first
    assert collection.offsets == ALL_PAGES


@pytest.mark.asyncio
async def test_kept_rows_never_answer_another_state_or_another_collection():
    collection, rebuilt = _open("c1"), _open("c2")
    await _kept_read(collection)
    collection.written = "after"

    newer = await _kept_read(collection, seen="run-2 completed")
    await _kept_read(rebuilt, seen="run-2 completed")

    assert newer["metadatas"][0]["written"] == "after"
    assert collection.offsets == ALL_PAGES * 2 and rebuilt.offsets == ALL_PAGES


@pytest.mark.asyncio
async def test_a_caller_that_names_no_slot_is_not_given_kept_rows():
    collection = _open()
    await _kept_read(collection)
    await read_rows_shared(collection, WHERE, seen=SEEN)

    assert collection.offsets == ALL_PAGES * 2


@pytest.mark.asyncio
async def test_a_failed_read_is_not_kept():
    collection = _open(fail_first=True)
    with pytest.raises(ConnectionError):
        await _kept_read(collection)

    assert len((await _kept_read(collection))["ids"]) == ROWS


@pytest.mark.asyncio
async def test_dropping_a_slot_forgets_its_rows_and_leaves_the_other():
    one, two = _open("c1"), _open("c2")
    await _kept_read(one, "s1")
    await _kept_read(two, "s2")

    chroma_shared_read.drop_kept_rows("s1")
    await _kept_read(one, "s1")
    await _kept_read(two, "s2")

    assert one.offsets == ALL_PAGES * 2 and two.offsets == ALL_PAGES


@pytest.mark.asyncio
async def test_a_read_still_running_when_its_slot_is_dropped_keeps_nothing():
    collection = _Gated()
    caller = asyncio.create_task(_kept_read(collection))
    await asyncio.sleep(0)
    assert await asyncio.to_thread(collection.entered.wait, 10)
    chroma_shared_read.drop_kept_rows("s1")
    collection.release.set()
    await caller

    assert "s1" not in chroma_shared_read._kept


@pytest.mark.asyncio
async def test_no_more_slots_are_kept_than_the_limit():
    for number in range(chroma_shared_read.KEEP_SLOTS + 2):
        await _kept_read(_open(f"c{number}"), f"s{number}")

    assert len(chroma_shared_read._kept) == chroma_shared_read.KEEP_SLOTS


@pytest.mark.asyncio
async def test_overlapping_callers_work_something_out_once_and_off_the_loop():
    rows = await read_rows_shared(_open(), WHERE, seen=SEEN)
    threads = []

    def work(read):
        threads.append(threading.current_thread().name)
        return len(read["ids"])

    assert await asyncio.gather(rows.once("count", work), rows.once("count", work)) == [ROWS, ROWS]
    assert await rows.once("count", work) == ROWS
    assert len(threads) == 1 and threads[0].startswith("analytics_")


@pytest.mark.asyncio
async def test_work_that_failed_is_done_again():
    rows = await read_rows_shared(_open(), WHERE, seen=SEEN)
    attempts = []

    def work(_read):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("disk gone")
        return "done"

    with pytest.raises(OSError):
        await rows.once("check", work)
    assert await rows.once("check", work) == "done"


@pytest.mark.asyncio
async def test_a_caller_after_a_drop_does_not_join_the_read_that_was_running():
    collection = _Gated()
    before = asyncio.create_task(_kept_read(collection))
    await asyncio.sleep(0)
    assert await asyncio.to_thread(collection.entered.wait, 10)
    chroma_shared_read.drop_kept_rows("s1")
    after = asyncio.create_task(_kept_read(collection))
    await asyncio.sleep(0)
    collection.release.set()
    old, new = await asyncio.gather(before, after)

    assert old is not new
    assert sorted(collection.offsets) == sorted(ALL_PAGES * 2)
    assert chroma_shared_read._kept["s1"][1] is new


def _work_out(collection, work, seen=SEEN):
    return worked_out_shared(collection, WHERE, seen=seen, keep_for="s1", work=work)


@pytest.mark.asyncio
async def test_what_was_worked_out_is_kept_for_the_same_state_and_not_the_rows():
    collection, runs = _open(), []

    def work(rows):
        runs.append(1)
        return rows["metadatas"][0]["written"]

    assert await _work_out(collection, work) == "before"
    collection.written = "after"
    assert await _work_out(collection, work) == "before"
    assert await _work_out(collection, work, seen="run-2 completed") == "after"
    assert len(runs) == 2 and "s1" not in chroma_shared_read._kept


@pytest.mark.asyncio
async def test_a_slot_dropped_while_the_work_runs_stores_nothing_of_it():
    collection = _open()
    entered, release = threading.Event(), threading.Event()

    def held_up(rows):
        entered.set()
        assert release.wait(10), "the test never released the work"
        return "old"

    caller = asyncio.create_task(_work_out(collection, held_up))
    assert await asyncio.to_thread(entered.wait, 10)
    chroma_shared_read.drop_kept_rows("s1")
    newer = await _work_out(collection, lambda rows: "new")
    release.set()

    assert (await caller, newer) == ("old", "new")
    assert await _work_out(collection, lambda rows: "not asked") == "new"
