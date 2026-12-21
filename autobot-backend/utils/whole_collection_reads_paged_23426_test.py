# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: the four whole-collection ``collection.get`` reads are paged and behave as the unpaged reads did."""

import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

from api import analytics_debt_store, knowledge_lint_chunks
from llc.kb import decision_log
from services import semantic_query_cache
from services.semantic_query_cache import SemanticQueryCache

PAGE = 4


class _Collection:
    """Sync or async ``get`` that refuses an unbounded read and honours limit/offset (and a loose ``where``)."""

    def __init__(self, rows, is_async=False, fail_at_call=None):
        self.rows = rows  # list of (id, metadata, document)
        self.calls = []
        self.deleted = []
        self.fail_at_call = fail_at_call
        if is_async:
            self.get = self._aget
            self.delete = self._adelete

    def _get(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs.get("limit") is not None and kwargs.get("offset") is not None, "unbounded read"
        if self.fail_at_call == len(self.calls):
            raise ConnectionError("Server disconnected")
        rows = self.rows[kwargs["offset"] : kwargs["offset"] + kwargs["limit"]]
        return {"ids": [r[0] for r in rows], "metadatas": [r[1] for r in rows], "documents": [r[2] for r in rows]}

    def get(self, **kwargs):
        return self._get(**kwargs)

    async def _aget(self, **kwargs):
        return self._get(**kwargs)

    async def _adelete(self, ids):
        self.deleted.extend(ids)


def _rows(n):
    return [(f"id{i}", {"n": i, "response_key": f"rk{i}"}, f"doc{i}") for i in range(n)]


def _assert_paged(col, total):
    assert len(col.calls) == total // PAGE + 1
    assert [c["offset"] for c in col.calls] == [i * PAGE for i in range(len(col.calls))]


# --- decision_log ---------------------------------------------------------------------------------------------


def _decisions(n):
    return [
        (f"d{i}", {"approval_type": "a" if i % 2 else "b", "decided_at": f"2026-01-{i + 1:02d}"}, f"t{i}")
        for i in range(n)
    ]


async def test_decision_filter_across_pages_matches_unpaged(monkeypatch):
    monkeypatch.setattr(decision_log, "METADATA_PAGE_SIZE", PAGE)
    col = _Collection(_decisions(10), is_async=True)
    items = await decision_log._filtered_decisions(col, "a", datetime(2026, 1, 4), datetime(2026, 1, 9))
    unpaged = [
        {**m, "id": i, "text": d}
        for i, m, d in _decisions(10)
        if m["approval_type"] == "a" and "2026-01-04T00:00:00" <= m["decided_at"] <= "2026-01-09T00:00:00"
    ]
    assert items == unpaged and len(items) == 2
    _assert_paged(col, 10)


async def test_decision_list_failure_mid_scan_returns_empty(monkeypatch):
    monkeypatch.setattr(decision_log, "METADATA_PAGE_SIZE", PAGE)
    col = _Collection(_decisions(10), is_async=True, fail_at_call=2)

    async def _kb():
        async def _get_collection(name):
            return col

        return SimpleNamespace(_async_chroma_client=SimpleNamespace(get_collection=_get_collection))

    monkeypatch.setitem(sys.modules, "knowledge", SimpleNamespace(get_knowledge_base=_kb))
    assert await decision_log.DecisionLogReader().list_decisions("c1") == []


async def test_decision_empty_collection():
    assert await decision_log._filtered_decisions(_Collection([], is_async=True), None, None, None) == []


# --- knowledge_lint_chunks ------------------------------------------------------------------------------------


async def test_lint_chunks_cover_every_page(monkeypatch):
    monkeypatch.setattr(knowledge_lint_chunks, "METADATA_PAGE_SIZE", PAGE)
    monkeypatch.setattr(knowledge_lint_chunks, "is_quarantined", lambda c: c["metadata"]["n"] == 6)
    col = _Collection(_rows(10))
    kb = SimpleNamespace(vector_store=SimpleNamespace(_collection=col))
    chunks = await knowledge_lint_chunks._fetch_all_chunks(kb)
    assert [c["text"] for c in chunks] == [f"doc{i}" for i in range(10)]
    assert [c.get("id") for c in chunks if c.get("quarantined")] == ["id6"]
    _assert_paged(col, 10)


async def test_lint_chunks_failure_propagates_like_the_unpaged_read(monkeypatch):
    monkeypatch.setattr(knowledge_lint_chunks, "METADATA_PAGE_SIZE", PAGE)
    kb = SimpleNamespace(vector_store=SimpleNamespace(_collection=_Collection(_rows(10), fail_at_call=2)))
    with pytest.raises(ConnectionError):
        await knowledge_lint_chunks._fetch_all_chunks(kb)


async def test_lint_chunks_empty_collection():
    kb = SimpleNamespace(vector_store=SimpleNamespace(_collection=_Collection([])))
    assert await knowledge_lint_chunks._fetch_all_chunks(kb) == []


# --- semantic_query_cache -------------------------------------------------------------------------------------


class _Redis:
    def __init__(self):
        self.deleted = []

    async def delete(self, key):
        self.deleted.append(key)
        return 1


def _cache(col, monkeypatch, redis):
    monkeypatch.setattr(semantic_query_cache, "METADATA_PAGE_SIZE", PAGE)

    async def _client(database=None):
        return redis

    monkeypatch.setattr(semantic_query_cache, "get_async_redis_client", _client)
    cache = SemanticQueryCache.__new__(SemanticQueryCache)
    cache._collection = col
    cache._hits = cache._misses = cache._stores = cache._errors = 0
    return cache


async def test_clear_pages_then_deletes_every_id_and_redis_key(monkeypatch):
    col, redis = _Collection(_rows(10), is_async=True), _Redis()
    result = await _cache(col, monkeypatch, redis).clear()
    assert result == {"chromadb_deleted": 10, "redis_deleted": 10}
    assert col.deleted == [f"id{i}" for i in range(10)]
    assert redis.deleted == [f"rk{i}" for i in range(10)]
    _assert_paged(col, 10)


async def test_clear_empty_collection_deletes_nothing(monkeypatch):
    col, redis = _Collection([], is_async=True), _Redis()
    assert await _cache(col, monkeypatch, redis).clear() == {"chromadb_deleted": 0, "redis_deleted": 0}
    assert col.deleted == [] and redis.deleted == []


async def test_clear_failure_mid_scan_deletes_nothing_and_is_swallowed(monkeypatch):
    col, redis = _Collection(_rows(10), is_async=True, fail_at_call=2), _Redis()
    result = await _cache(col, monkeypatch, redis).clear()
    assert result == {"chromadb_deleted": 0, "redis_deleted": 0}
    assert col.deleted == [] and redis.deleted == []


# --- analytics_debt_store -------------------------------------------------------------------------------------


def _problem_rows(n):
    return [(f"p{i}", {"problem_type": "t", "line_number": i + 1, "file_path": f"f{i}"}, "") for i in range(n)]


def test_problems_page_keeps_where_and_returns_every_row(monkeypatch):
    monkeypatch.setattr(analytics_debt_store, "METADATA_PAGE_SIZE", PAGE)
    col = _Collection(_problem_rows(10))
    problems = analytics_debt_store.get_problems_from_chromadb(col, "src")
    assert [p["file_path"] for p in problems] == [f"f{i}" for i in range(10)]
    assert all(c["where"] == {"$and": [{"type": "problem"}, {"source_id": "src"}]} for c in col.calls)
    _assert_paged(col, 10)


def test_problems_failure_mid_scan_returns_empty_as_before(monkeypatch):
    monkeypatch.setattr(analytics_debt_store, "METADATA_PAGE_SIZE", PAGE)
    col = _Collection(_problem_rows(10), fail_at_call=2)
    assert analytics_debt_store.get_problems_from_chromadb(col, "src") == []


def test_problems_empty_collection_and_missing_collection():
    assert analytics_debt_store.get_problems_from_chromadb(_Collection([]), "src") == []
    assert analytics_debt_store.get_problems_from_chromadb(None, "src") == []
