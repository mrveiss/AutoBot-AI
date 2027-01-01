# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426 follow-up: the analytics code-collection scans are paged; the cache clear is batched and None-safe."""

import pytest

from api import analytics_code
from api.codebase_analytics import problem_query
from api.codebase_analytics.problem_query import source_problem_metadatas
from services import semantic_query_cache
from services.semantic_query_cache import SemanticQueryCache

PAGE = 4


class _Collection:
    """Sync or async ``get``/``delete``: refuses an unbounded read, honours limit/offset, records every call."""

    def __init__(self, metas, is_async=False, fail_at_call=None):
        self.metas = metas
        self.calls = []
        self.delete_calls = []
        self.fail_at_call = fail_at_call
        if is_async:
            self.get, self.delete = self._aget, self._adelete

    def _read(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs.get("limit") is not None and kwargs.get("offset") is not None, "unbounded read"
        if self.fail_at_call == len(self.calls):
            raise ConnectionError("Server disconnected")
        lo = kwargs["offset"]
        rows = list(enumerate(self.metas))[lo : lo + kwargs["limit"]]
        return {"ids": [f"id{i}" for i, _ in rows], "metadatas": [m for _, m in rows]}

    def get(self, **kwargs):
        return self._read(**kwargs)

    async def _aget(self, **kwargs):
        return self._read(**kwargs)

    async def _adelete(self, ids):
        self.delete_calls.append(list(ids))


def _metas(n):
    return [{"n": i, "response_key": f"rk{i}"} for i in range(n)]


# --- analytics_code._security_issue_count (sync) --------------------------------------------------------------


def _count(col, monkeypatch):
    monkeypatch.setattr(analytics_code, "METADATA_PAGE_SIZE", PAGE)
    monkeypatch.setattr("api.codebase_analytics.storage.get_code_collection", lambda *_: col)
    return analytics_code._security_issue_count("src")


def test_security_count_spans_pages_and_keeps_where(monkeypatch):
    col = _Collection(_metas(10))
    assert _count(col, monkeypatch) == 10
    assert len(col.calls) == 3 and all(c["where"] == col.calls[0]["where"] and c["where"] for c in col.calls)


def test_security_count_exact_multiple_has_one_trailing_empty_read(monkeypatch):
    col = _Collection(_metas(8))
    assert _count(col, monkeypatch) == 8
    assert [c["offset"] for c in col.calls] == [0, 4, 8]


def test_security_count_empty_none_and_failure(monkeypatch):
    assert _count(_Collection([]), monkeypatch) == 0
    assert _count(None, monkeypatch) is None
    with pytest.raises(ConnectionError):
        _count(_Collection(_metas(10), fail_at_call=2), monkeypatch)


# --- problem_query.source_problem_metadatas (async; analytics_quality) ----------------------------------------


async def test_problem_metadatas_multi_page_equals_unpaged_and_keeps_where(monkeypatch):
    monkeypatch.setattr(problem_query, "METADATA_PAGE_SIZE", PAGE)
    col = _Collection(_metas(10), is_async=True)
    assert await source_problem_metadatas(col, "src") == _metas(10)
    want = problem_query.problem_where("src", None, None)
    assert [c["where"] for c in col.calls] == [want] * 3


async def test_problem_metadatas_exact_multiple_no_duplicates(monkeypatch):
    monkeypatch.setattr(problem_query, "METADATA_PAGE_SIZE", PAGE)
    col = _Collection(_metas(8), is_async=True)
    assert await source_problem_metadatas(col, "src") == _metas(8)
    assert [c["offset"] for c in col.calls] == [0, 4, 8]


async def test_problem_metadatas_empty_and_failure(monkeypatch):
    monkeypatch.setattr(problem_query, "METADATA_PAGE_SIZE", PAGE)
    assert await source_problem_metadatas(_Collection([], is_async=True), "src") == []
    with pytest.raises(ConnectionError):
        await source_problem_metadatas(_Collection(_metas(10), is_async=True, fail_at_call=2), "src")


# --- SemanticQueryCache.clear ---------------------------------------------------------------------------------


class _Redis:
    def __init__(self):
        self.deleted = []

    async def delete(self, key):
        self.deleted.append(key)
        return 1


def _cache(col, monkeypatch, batch=3):
    monkeypatch.setattr(semantic_query_cache, "METADATA_PAGE_SIZE", PAGE)
    monkeypatch.setattr(semantic_query_cache, "CLEAR_BATCH", batch)
    redis = _Redis()

    async def _client(database=None):
        return redis

    monkeypatch.setattr(semantic_query_cache, "get_async_redis_client", _client)
    cache = SemanticQueryCache.__new__(SemanticQueryCache)
    cache._collection = col
    cache._hits = cache._misses = cache._stores = cache._errors = 0
    return cache, redis


async def test_clear_deletes_in_batches_no_larger_than_the_batch(monkeypatch):
    col = _Collection(_metas(10), is_async=True)
    cache, redis = _cache(col, monkeypatch, batch=3)
    assert await cache.clear() == {"chromadb_deleted": 10, "redis_deleted": 10}
    assert [len(c) for c in col.delete_calls] == [3, 3, 3, 1]
    assert [i for c in col.delete_calls for i in c] == [f"id{i}" for i in range(10)]
    assert len(redis.deleted) == 10


async def test_clear_exact_multiple_of_page_and_batch(monkeypatch):
    col = _Collection(_metas(8), is_async=True)
    cache, _ = _cache(col, monkeypatch, batch=4)
    assert (await cache.clear())["chromadb_deleted"] == 8
    assert [c["offset"] for c in col.calls] == [0, 4, 8]
    assert [len(c) for c in col.delete_calls] == [4, 4]


async def test_clear_survives_none_metadata(monkeypatch):
    metas = _metas(6)
    metas[2] = None
    col = _Collection(metas, is_async=True)
    cache, redis = _cache(col, monkeypatch)
    assert await cache.clear() == {"chromadb_deleted": 6, "redis_deleted": 5}
    assert "rk2" not in redis.deleted


async def test_clear_empty_collection_deletes_nothing(monkeypatch):
    col = _Collection([], is_async=True)
    cache, _ = _cache(col, monkeypatch)
    assert await cache.clear() == {"chromadb_deleted": 0, "redis_deleted": 0}
    assert col.delete_calls == []
