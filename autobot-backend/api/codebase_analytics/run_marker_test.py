# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24586: a request shares a read of the findings only with requests that saw the same run state.

The run record is the real one (``run_status``) over an in-memory store.
"""

import asyncio
import threading
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from api.codebase_analytics import run_status
from api.codebase_analytics.endpoints import report as report_mod
from api.codebase_analytics.run_marker import read_rows_as_seen
from api.codebase_analytics.run_state_read_paths_21003_test import _RunStore
from utils import chroma_shared_read

_WHERE = {"source_id": "src"}


@pytest.fixture
def run_store():
    store = _RunStore()
    with (
        patch.object(run_status, "get_run_collection_async", AsyncMock(return_value=store)),
        patch.object(run_status, "_source_exists", AsyncMock(return_value=True)),
    ):
        yield store


class _Held:
    """A collection whose reads wait for ``release``; ``reads`` counts the reads that reached it."""

    def __init__(self):
        self.reads = 0
        self.release = threading.Event()

    def get(self, limit, offset, where=None, include=None):
        self.reads += 1
        assert self.release.wait(10), "the test never released the read"
        return {"ids": [], "metadatas": []}


async def _labelled_request(collection):
    await run_status.run_response_fields("src")
    return await read_rows_as_seen(collection, _WHERE)


async def _until_waiting(count):
    """Give the loop turns until *count* callers wait for a shared read."""
    while sum(audience.waiting for audience in chroma_shared_read._audiences.values()) < count:
        await asyncio.sleep(0)


async def _join(collection, request, callers):
    """Start *request* beside *callers* and wait until it waits for a read too."""
    callers.append(asyncio.create_task(request(collection)))
    await asyncio.wait_for(_until_waiting(len(callers)), 10)


async def _reads_for(collection, callers):
    collection.release.set()
    await asyncio.gather(*callers)
    return collection.reads


@pytest.mark.asyncio
async def test_requests_that_saw_the_same_run_state_share_a_read(run_store):
    await run_status.record_run_started("src", "run-1")
    collection, callers = _Held(), []
    await _join(collection, _labelled_request, callers)
    await _join(collection, _labelled_request, callers)

    assert await _reads_for(collection, callers) == 1


@pytest.mark.asyncio
async def test_a_request_that_saw_the_run_completed_does_not_join_a_read_begun_while_it_ran(run_store):
    await run_status.record_run_started("src", "run-1")
    collection, callers = _Held(), []
    await _join(collection, _labelled_request, callers)
    await run_status.record_run_finished("src", "run-1", "completed")
    await _join(collection, _labelled_request, callers)

    assert await _reads_for(collection, callers) == 2


@pytest.mark.asyncio
async def test_a_caller_that_read_no_run_state_neither_joins_nor_lends_its_read(run_store):
    def _unlabelled(collection):
        return read_rows_as_seen(collection, _WHERE)

    collection, callers = _Held(), []
    await _join(collection, _unlabelled, callers)
    await _join(collection, _labelled_request, callers)  # no run record: still a state that was read

    assert await _reads_for(collection, callers) == 2


@pytest.mark.asyncio
async def test_the_report_reads_the_run_state_before_its_problems(run_store):
    reads_at_fetch = []

    async def _fetch(_source_id, _root):
        reads_at_fetch.append(run_store.reads)
        return []

    with (
        patch.object(report_mod, "resolve_scan_root", AsyncMock(return_value=Path("."))),
        patch.object(report_mod, "_fetch_problems_from_chromadb", _fetch),
    ):
        await report_mod.generate_analysis_report(source_id="src", quick=True)

    assert reads_at_fetch and reads_at_fetch[0] > 0
