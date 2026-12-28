# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The analysis store keeps its invariants across interrupted and concurrent writes (#18748).

Count cap, latest-pointer healing, retried deletes, and history/trends agreeing on which records exist.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import TimeoutError as RedisTimeoutError

from api import code_intelligence_analysis as mod
from api import code_intelligence_analysis_store as store
from auth_middleware import check_admin_permission
from testkit.fake_analysis_redis import FakeAnalysisRedis, analysis_record


@pytest.fixture
def fake():
    redis = FakeAnalysisRedis()

    async def _redis():
        return redis

    with patch.object(store, "_redis", _redis):
        yield redis


@pytest.fixture(autouse=True)
def _clock():
    """A strictly increasing store clock, so back-to-back saves never share a score."""
    ticks = itertools.count(int(time.time()))
    with patch.object(store, "_now", lambda: float(next(ticks))):
        yield


@pytest.fixture
def client(fake):
    app = FastAPI()
    app.include_router(mod.router, prefix="/code-intelligence")
    app.dependency_overrides[check_admin_permission] = lambda: True
    return TestClient(app)


async def _save(analysis_id, **kwargs):
    record = analysis_record(analysis_id, **kwargs)
    await store.save_analysis(record, record["code"])


def _later(seconds):
    return datetime.now(tz=timezone.utc) + timedelta(seconds=seconds)


@pytest.mark.asyncio
async def test_the_count_cap_holds_when_the_cleanup_after_publication_fails(fake):
    with patch.object(store, "ANALYSIS_MAX_RECORDS", 1):
        await _save("a", when=_later(0))
        with patch.object(store, "_forget", AsyncMock(side_effect=RuntimeError("redis dropped"))):
            await _save("b", when=_later(1))  # published, then the cleanup fails; save_analysis logs it
    assert list(fake.index) == ["b"]


@pytest.mark.asyncio
async def test_a_read_finishes_a_trim_a_lowered_cap_left_undone(fake):
    for n in range(3):
        await _save(f"r{n}", when=_later(n))
    with patch.object(store, "ANALYSIS_MAX_RECORDS", 1):
        assert [s["id"] for s in await store.list_summaries(limit=10)] == ["r2"]
    assert list(fake.index) == ["r2"]


@pytest.mark.asyncio
async def test_a_heal_with_no_survivor_keeps_the_pointer_a_concurrent_save_set(fake):
    await _save("v_dead", filename="v.py", when=_later(0))
    del fake.data[store._key("v_dead")]
    real_hvals = fake.hvals

    async def _hvals_then_racing_save(key):
        snapshot = await real_hvals(key)  # the heal sees only v_dead's summary
        await _save("v_racing", filename="v.py", when=_later(5))  # lands before the heal drops the pointer
        return snapshot

    with patch.object(fake, "hvals", _hvals_then_racing_save):
        assert await store.get_latest_for_file("v.py") is None  # the snapshot had no survivor
    assert fake.data[store.ANALYSIS_LATEST_KEY][store.analysis_lookup_key("v.py")] == "v_racing"
    assert (await store.get_latest_for_file("v.py"))["id"] == "v_racing"


@pytest.mark.asyncio
async def test_a_read_removes_an_orphan_so_the_next_page_is_full(fake):
    for name in ("a", "b", "c"):
        await _save(name, filename=f"{name}.py")
    del fake.data[store._key("c")]  # the newest id lost its payload; index and summary entries remain
    assert [s["id"] for s in await store.list_summaries(limit=2)] == ["b"]  # short page, orphan cleaned
    assert "c" not in fake.index and "c" not in fake.data[store.ANALYSIS_SUMMARY_KEY]
    assert [s["id"] for s in await store.list_summaries(limit=2)] == ["b", "a"]


@pytest.mark.asyncio
async def test_a_pointer_is_dropped_only_while_it_names_a_removed_id(fake):
    fake.data[store.ANALYSIS_LATEST_KEY] = {"v.py": "kept", "w.py": "gone"}
    await store._drop_latest_if(fake, "v.py", {"gone"})
    await store._drop_latest_if(fake, "w.py", {"gone"})
    assert fake.data[store.ANALYSIS_LATEST_KEY] == {"v.py": "kept"}


def test_a_delete_retried_after_a_timeout_finishes_the_removal_and_succeeds(client, fake):
    asyncio.run(_save("half"))
    real_hdel = fake.hdel
    calls = []

    async def _hdel_times_out_once(key, *fields):
        calls.append(fields)
        if len(calls) == 1:  # the record is already deleted when this fails
            raise RedisTimeoutError("timeout")
        return await real_hdel(key, *fields)

    with patch.object(fake, "hdel", _hdel_times_out_once):
        assert client.delete("/code-intelligence/analysis/half").status_code == 503
        assert store._key("half") not in fake.data and "half" in fake.index
        assert client.delete("/code-intelligence/analysis/half").json() == {"status": "deleted", "id": "half"}
    assert "half" not in fake.index and "half" not in fake.data.get(store.ANALYSIS_SUMMARY_KEY, {})
    assert client.delete("/code-intelligence/analysis/half").status_code == 404


def test_history_lists_summaries_without_loading_any_snippet(client, fake):
    asyncio.run(_save("h1", code="x" * 5000, filename="h.py"))
    asyncio.run(_save("h2", code="y", filename=store.INLINE_FILENAME))
    fake.mget_calls = 0
    with patch.object(store, "_load", AsyncMock(side_effect=AssertionError("history must not load snippets"))):
        body = client.get("/code-intelligence/history").json()
    assert fake.mget_calls == 0
    first, second = body["analyses"]
    assert (first["id"], first["filename"], first["language"], first["code"]) == ("h2", None, "python", "")
    assert (second["id"], second["filename"], second["quality_score"]) == ("h1", "h.py", 80.0)
    assert second["timestamp"]


def test_history_and_trends_both_drop_a_record_whose_payload_was_evicted(client, fake):
    asyncio.run(_save("kept", quality=60, issues=1))
    asyncio.run(_save("evicted", quality=90, issues=5))
    del fake.data[store._key("evicted")]  # maxmemory eviction took the payload; its index entry and summary remain
    history = client.get("/code-intelligence/history").json()["analyses"]
    trends = client.get("/code-intelligence/trends?days=7").json()["trends"]
    assert [a["id"] for a in history] == ["kept"]
    assert [(t["quality_score"], t["issues_count"]) for t in trends] == [(60.0, 1)]


def test_the_stored_summary_carries_what_the_history_list_reads():
    summary = store.summarize(analysis_record("s", filename="s.py"), 1.0)
    assert summary["language"] == "python" and summary["filename"] == "s.py" and summary["quality_score"] == 80.0
