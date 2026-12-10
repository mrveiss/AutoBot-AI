# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lease fencing: a run that lost its source claim writes nothing more (#22435)."""

from unittest.mock import AsyncMock

import pytest

from api.codebase_analytics import index_dedup, indexing_phases
from api.codebase_analytics.index_fence import FencedCollection, RunFence, RunSuperseded

KEY = "source:src-1"


class FakeRedis:
    def __init__(self, holder):
        self.data = {f"{index_dedup._RUN_PREFIX}{KEY}": holder} if holder else {}

    async def get(self, name):
        return self.data.get(name)


class FakeCollection:
    def __init__(self):
        self.writes = []

    async def upsert(self, **kwargs):
        self.writes.append(("upsert", kwargs))

    async def delete(self, **kwargs):
        self.writes.append(("delete", kwargs))

    async def get(self, **kwargs):
        return {"ids": []}


def _redis(monkeypatch, holder):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=FakeRedis(holder)))


async def test_holds_run_true_for_owner_bytes_and_unowned(monkeypatch):
    _redis(monkeypatch, b"mine")
    assert await index_dedup.holds_run(KEY, "mine") is True
    _redis(monkeypatch, None)
    assert await index_dedup.holds_run(KEY, "mine") is True


async def test_holds_run_false_when_another_task_holds_it(monkeypatch):
    _redis(monkeypatch, "newer")
    assert await index_dedup.holds_run(KEY, "mine") is False


async def test_holds_run_true_when_redis_is_unavailable(monkeypatch):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    assert await index_dedup.holds_run(KEY, "mine") is True


async def test_run_holding_its_claim_writes_normally(monkeypatch):
    _redis(monkeypatch, "mine")
    inner = FakeCollection()
    fenced = FencedCollection(inner, RunFence("src-1", None, "mine"))
    await fenced.upsert(ids=["a"])
    await fenced.delete(ids=["a"])
    assert await fenced.get() == {"ids": []}
    assert [name for name, _ in inner.writes] == ["upsert", "delete"]


async def test_run_that_lost_its_claim_performs_no_further_write(monkeypatch):
    _redis(monkeypatch, "mine")
    inner = FakeCollection()
    fenced = FencedCollection(inner, RunFence("src-1", None, "mine"))
    await fenced.upsert(ids=["a"])
    _redis(monkeypatch, "newer")
    with pytest.raises(RunSuperseded):
        await fenced.upsert(ids=["b"])
    with pytest.raises(RunSuperseded):
        await fenced.delete(ids=["a"])
    assert [kw["ids"] for _, kw in inner.writes] == [["a"]]


async def test_hardcodes_are_not_stored_after_losing_the_claim(monkeypatch):
    _redis(monkeypatch, "newer")
    store = AsyncMock(return_value=3)
    monkeypatch.setattr(indexing_phases, "_store_hardcodes_to_redis", store)
    monkeypatch.setattr(indexing_phases, "_prepare_batch_data", AsyncMock(return_value=([], [], [])))
    with pytest.raises(RunSuperseded):
        await indexing_phases._store_analysis_batches(
            {"all_hardcodes": [{"type": "ip"}]},
            FakeCollection(),
            "mine",
            None,
            None,
            None,
            None,
            None,
            {},
            source_id="src-1",
            fence=RunFence("src-1", None, "mine"),
        )
    store.assert_not_awaited()


async def test_superseded_run_ends_cancelled_not_failed_and_leaves_run_record(monkeypatch, caplog):
    from api.codebase_analytics import scanner

    save = AsyncMock()
    finished = AsyncMock()
    monkeypatch.setattr(scanner, "_save_task_to_redis_bound", save)
    monkeypatch.setattr(scanner, "record_run_finished", finished)
    scanner.indexing_tasks["mine"] = {"status": "running"}
    try:
        await scanner._end_superseded("mine", KEY)
        assert scanner.indexing_tasks["mine"]["status"] == "cancelled"
    finally:
        scanner.indexing_tasks.pop("mine", None)
    save.assert_awaited_once_with("mine")
    finished.assert_not_awaited()
