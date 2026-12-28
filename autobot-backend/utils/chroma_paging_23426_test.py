# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: every full-collection read goes through the pager: bounded pages, never one limit-less get."""

import pytest

from utils.chroma_paging import (
    iter_collection_pages,
    iter_collection_pages_sync,
    threaded_read,
)


class _FakeCollection:
    """A collection of ``total`` rows that records every call and honours limit/offset like Chroma."""

    def __init__(self, total):
        self.total = total
        self.calls = []

    def get(self, **kwargs):
        self.calls.append(kwargs)
        limit, offset = kwargs.get("limit"), kwargs.get("offset")
        assert limit is not None and offset is not None, "a read without limit+offset is the defect"
        ids = [f"id{i}" for i in range(self.total)][offset : offset + limit]
        return {"ids": ids}

    async def aget(self, **kwargs):
        return self.get(**kwargs)


def _drain_sync(collection, **kwargs):
    return [page["ids"] for page in iter_collection_pages_sync(collection.get, **kwargs)]


async def _drain(read, **kwargs):
    return [page["ids"] async for page in iter_collection_pages(read, **kwargs)]


def test_every_sync_read_carries_limit_and_offset_and_the_callers_kwargs():
    col = _FakeCollection(25)
    pages = _drain_sync(col, page_size=10, include=["metadatas"], where={"a": 1})
    assert [len(p) for p in pages] == [10, 10, 5]
    assert [c["offset"] for c in col.calls] == [0, 10, 20]
    assert all(c["limit"] == 10 and c["include"] == ["metadatas"] and c["where"] == {"a": 1} for c in col.calls)


def test_a_short_page_stops_the_scan_without_a_trailing_read():
    col = _FakeCollection(25)
    _drain_sync(col, page_size=10)
    assert len(col.calls) == 3


def test_an_exact_multiple_ends_on_one_empty_read_and_yields_no_empty_page():
    col = _FakeCollection(20)
    pages = _drain_sync(col, page_size=10)
    assert [len(p) for p in pages] == [10, 10]
    assert len(col.calls) == 3


def test_an_empty_collection_yields_nothing():
    col = _FakeCollection(0)
    assert _drain_sync(col, page_size=10) == []
    assert len(col.calls) == 1


def test_max_rows_trims_the_last_request_and_stops():
    col = _FakeCollection(100)
    pages = _drain_sync(col, page_size=10, max_rows=25)
    assert [len(p) for p in pages] == [10, 10, 5]
    assert [c["limit"] for c in col.calls] == [10, 10, 5]


@pytest.mark.asyncio
async def test_an_async_read_is_awaited_per_page():
    col = _FakeCollection(25)
    pages = await _drain(col.aget, page_size=10)
    assert [len(p) for p in pages] == [10, 10, 5]


@pytest.mark.asyncio
async def test_a_blocking_read_works_through_the_async_pager_when_wrapped_or_not():
    col = _FakeCollection(12)
    assert [len(p) for p in await _drain(col.get, page_size=5)] == [5, 5, 2]
    col2 = _FakeCollection(12)
    assert [len(p) for p in await _drain(threaded_read(col2.get), page_size=5)] == [5, 5, 2]
    assert all("limit" in c and "offset" in c for c in col2.calls)


@pytest.mark.asyncio
async def test_an_empty_collection_yields_nothing_async():
    assert await _drain(_FakeCollection(0).aget, page_size=10) == []


@pytest.mark.asyncio
async def test_fold_pages_keeps_only_the_accumulator_and_reads_every_page_with_a_limit():
    from utils.chroma_paging import count_ids, fold_pages

    col = _FakeCollection(25)
    assert await fold_pages(col.get, page_size=10, fold=count_ids, initial=0) == 25
    assert [c["limit"] for c in col.calls] == [10, 10, 10]


@pytest.mark.asyncio
async def test_the_metadata_folds_tally_flags_and_collect_flagged_ids():
    from utils.chroma_paging import collect_ids_with, fold_pages, tally_flagged

    class _Meta:
        def get(self, **kwargs):
            lo, hi = kwargs["offset"], min(7, kwargs["offset"] + kwargs["limit"])
            ids = [f"i{n}" for n in range(lo, hi)]
            return {
                "ids": ids,
                "metadatas": [{"resolved": "true" if n % 2 else "false", "node_kind": n < 3} for n in range(lo, hi)],
            }

    tally = await fold_pages(_Meta().get, page_size=3, fold=tally_flagged("resolved"), initial=(0, 0))
    assert tally == (7, 3)
    ids = await fold_pages(_Meta().get, page_size=3, fold=collect_ids_with("node_kind"), initial=set())
    assert ids == {"i0", "i1", "i2"}


def test_sample_offsets_are_evenly_spaced_bounded_and_span_the_collection():
    from utils.chroma_paging import sample_page_offsets

    offsets = sample_page_offsets(total=1000, page_size=100, sample=300)
    assert offsets == [0, 450, 900], "3 pages: first, middle and last"
    assert sample_page_offsets(total=50, page_size=100, sample=300) == [0]
    assert sample_page_offsets(total=0, page_size=100, sample=300) == []
    capped = sample_page_offsets(total=250, page_size=100, sample=10_000)
    assert capped[0] == 0 and capped[-1] == 150 and len(capped) <= 3, "never more pages than the collection has"


@pytest.mark.asyncio
async def test_iter_sample_pages_reads_with_limit_and_offset_only_at_the_sample_offsets():
    from utils.chroma_paging import iter_sample_pages

    col = _FakeCollection(1000)
    pages = [p["ids"] async for p in iter_sample_pages(col.get, total=1000, page_size=100, sample=300)]
    assert [c["offset"] for c in col.calls] == [0, 450, 900]
    assert [len(p) for p in pages] == [100, 100, 100]
