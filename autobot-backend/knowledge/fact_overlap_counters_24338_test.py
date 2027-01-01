# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24338: the fact counters are right after a fact is stored again while its old copy is being deleted.

A fact is counted when its row is inserted and uncounted when its row goes. The write and the delete here are the
real ones, over a fake session and a fake Redis.
"""

from __future__ import annotations

from collections import Counter
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest

import knowledge.fact_delete as delete_mod
from knowledge import fact_store
from knowledge.facts import FactsMixin
from models.knowledge_fact import KnowledgeFact
from testkit.fake_async_session import FakeAsyncSession, FakeResult


class _KB(FactsMixin):
    def __init__(self) -> None:
        self.redis_client, self.vector_store, self.ownership_manager = fakeredis.FakeRedis(), None, None
        self.stats: Counter = Counter()
        self.ensure_initialized = self._schedule_bm25_refresh = MagicMock()
        self._vectorize_fact_in_chromadb = self._delete_fact_from_vector_store = AsyncMock()

    async def _increment_stat(self, field, amount=1):
        self.stats[field] += amount

    async def _decrement_stat(self, field, amount=1):
        self.stats[field] -= amount

    def redis(self):
        return self.redis_client


@pytest.fixture
def session(monkeypatch) -> FakeAsyncSession:
    def _remove(statement) -> FakeResult:
        """The row delete by id: the fake session runs no SQL, so it is done here, with the count of rows."""
        assert statement.is_delete
        return FakeResult(rowcount=int(fake.rows.pop((KnowledgeFact, "f1"), None) is not None))

    fake = FakeAsyncSession(default_result=_remove)
    monkeypatch.setattr("knowledge.fact_store.get_async_session_factory", lambda: lambda: fake)
    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", AsyncMock())
    monkeypatch.setattr(delete_mod, "unindex_deleted_fact", AsyncMock())
    monkeypatch.setattr(delete_mod, "invalidate_fact_rows", MagicMock())
    return fake


def _counts(kb: _KB) -> tuple:
    return kb.stats["total_facts"], kb.stats["total_vectors"]


@pytest.mark.parametrize("by", ["checked", "by-id"])
@pytest.mark.parametrize("stored_again", [True, False], ids=["overlap", "contrast-plain-delete"])
async def test_the_counters_match_the_rows_after_the_delete(session, monkeypatch, by, stored_again) -> None:
    kb, written = _KB(), []
    await kb._store_and_vectorize_fact("f1", "old", {})

    async def _write_after_the_row_went(_fact_id: str) -> None:
        if stored_again and not written:
            written.append(True)
            await kb._store_and_vectorize_fact("f1", "new", {})

    checked = await fact_store.load_fact("f1")
    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", _write_after_the_row_went)
    delete = kb.delete_fact("f1") if by == "by-id" else kb.delete_fact_if_unchanged("f1", checked)

    assert (await delete)["status"] == "success"
    stored = len(session.rows)
    assert stored == int(stored_again)
    assert _counts(kb) == (stored, stored)


async def test_a_text_that_replaces_one_is_not_counted_again(session) -> None:
    kb = _KB()

    await kb._store_and_vectorize_fact("f1", "old", {})
    await kb._store_and_vectorize_fact("f1", "new", {})

    assert _counts(kb) == (1, 1)
