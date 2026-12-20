# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for VerbatimStore (Issue #5070).

Tests cover:
- append + search roundtrip (mocked ChromaDB)
- append-only semantics (no deletes during write)
- session_filter scoping
- delete_session
"""

from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from memory.verbatim_store import UNSCOPED_ALL_USERS, VerbatimStore

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_collection(stored: List[Dict[str, Any]] | None = None) -> MagicMock:
    """Return a mock AsyncChromaCollection pre-wired with canned query results."""
    if stored is None:
        stored = []

    collection = MagicMock()
    collection.add = AsyncMock()
    collection.delete = AsyncMock()

    def _conditions(where):
        """Normalize a flat {field: {"$eq": v}} or {"$and": [...]} where clause."""
        if not where:
            return []
        return where["$and"] if "$and" in where else [where]

    async def _query(
        query_texts=None,
        n_results=10,
        where=None,
        include=None,
    ):
        items = stored
        for cond in _conditions(where):
            for field, op in cond.items():
                val = op.get("$eq")
                if val is not None:
                    items = [i for i in items if i.get(field) == val]
        limit = min(n_results, len(items))
        return {
            "ids": [[i["id"] for i in items[:limit]]],
            "documents": [[i["text"] for i in items[:limit]]],
            "metadatas": [
                [
                    {
                        "session_id": i.get("session_id", ""),
                        "role": i.get("role", ""),
                        "user_id": i.get("user_id", ""),
                    }
                    for i in items[:limit]
                ]
            ],
            "distances": [[0.1 * j for j in range(limit)]],
        }

    async def _get(where=None, include=None, limit=None, offset=None):
        assert limit is not None and offset is not None, "unbounded read (#23426)"
        sid = (where or {}).get("session_id", {}).get("$eq")
        items = [i for i in stored if i.get("session_id") == sid] if sid else stored
        return {"ids": [i["id"] for i in items[offset : offset + limit]]}

    collection.query = _query
    collection.get = _get
    return collection


async def _store_with_collection(collection: MagicMock) -> VerbatimStore:
    """Return a VerbatimStore whose internal collection is already set."""
    store = VerbatimStore()
    store._collection = collection
    return store


# ---------------------------------------------------------------------------
# Tests: append
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_append_returns_chunk_id():
    col = _make_collection()
    store = await _store_with_collection(col)

    chunk_id = await store.append(
        session_id="sess-1",
        turn=0,
        role="user",
        text="Hello, world!",
    )

    assert chunk_id.startswith("sess-1_t0_user_")
    col.add.assert_called_once()


@pytest.mark.asyncio
async def test_append_uses_add_not_upsert():
    """Append must be append-only — must call add(), never upsert()."""
    col = _make_collection()
    col.upsert = AsyncMock()
    store = await _store_with_collection(col)

    await store.append(session_id="sess-2", turn=1, role="assistant", text="Hi!")

    col.add.assert_called_once()
    col.upsert.assert_not_called()


@pytest.mark.asyncio
async def test_append_stores_metadata():
    captured = {}

    async def _add(ids, documents, metadatas, **_):
        captured["ids"] = ids
        captured["metadatas"] = metadatas

    col = _make_collection()
    col.add = _add
    store = await _store_with_collection(col)

    ts = datetime(2025, 1, 1, tzinfo=timezone.utc)
    await store.append(
        session_id="s1",
        turn=3,
        role="user",
        text="query text",
        timestamp=ts,
        user_id="u42",
    )

    meta = captured["metadatas"][0]
    assert meta["session_id"] == "s1"
    assert meta["turn"] == 3
    assert meta["role"] == "user"
    assert meta["user_id"] == "u42"
    assert "2025-01-01" in meta["timestamp"]


@pytest.mark.asyncio
async def test_append_rejects_empty_text():
    col = _make_collection()
    store = await _store_with_collection(col)

    with pytest.raises(ValueError, match="text cannot be empty"):
        await store.append(session_id="s1", turn=0, role="user", text="")


@pytest.mark.asyncio
async def test_append_rejects_invalid_role():
    col = _make_collection()
    store = await _store_with_collection(col)

    with pytest.raises(ValueError, match="role must be"):
        await store.append(session_id="s1", turn=0, role="system", text="ok")


# ---------------------------------------------------------------------------
# Tests: search
# ---------------------------------------------------------------------------

_STORED = [
    {"id": "s1_t0_user_aa", "text": "How do I reset the system?", "session_id": "s1", "role": "user"},
    {"id": "s1_t0_asst_bb", "text": "Use the reset command.", "session_id": "s1", "role": "assistant"},
    {"id": "s2_t0_user_cc", "text": "What is the weather?", "session_id": "s2", "role": "user"},
]


@pytest.mark.asyncio
async def test_search_returns_results():
    col = _make_collection(_STORED)
    store = await _store_with_collection(col)

    results = await store.search("reset system", user_id=UNSCOPED_ALL_USERS)

    assert len(results) >= 1
    assert all("text" in r and "score" in r and "id" in r for r in results)


@pytest.mark.asyncio
async def test_search_session_filter():
    col = _make_collection(_STORED)
    store = await _store_with_collection(col)

    results = await store.search("weather", user_id=UNSCOPED_ALL_USERS, session_filter="s2")

    # All returned results should be from session s2
    assert all(r["metadata"]["session_id"] == "s2" for r in results)


@pytest.mark.asyncio
async def test_search_empty_query_returns_empty():
    col = _make_collection(_STORED)
    store = await _store_with_collection(col)

    results = await store.search("", user_id=UNSCOPED_ALL_USERS)
    assert results == []


@pytest.mark.asyncio
async def test_search_invalid_limit_raises():
    col = _make_collection()
    store = await _store_with_collection(col)

    with pytest.raises(ValueError, match="limit must be positive"):
        await store.search("query", user_id=UNSCOPED_ALL_USERS, limit=0)


# ---------------------------------------------------------------------------
# Tests: search() user_id scoping (#16701)
# ---------------------------------------------------------------------------

_STORED_TWO_USERS = [
    {"id": "a1", "text": "reset the system", "session_id": "s1", "role": "user", "user_id": "user-a"},
    {"id": "b1", "text": "reset the router", "session_id": "s2", "role": "user", "user_id": "user-b"},
]


@pytest.mark.asyncio
async def test_search_never_returns_another_users_chunks():
    col = _make_collection(_STORED_TWO_USERS)
    store = await _store_with_collection(col)

    results = await store.search("reset", user_id="user-a")

    assert [r["id"] for r in results] == ["a1"], f"user-a's search must not see user-b's chunk: {results}"


@pytest.mark.asyncio
async def test_search_is_symmetric_for_the_other_user():
    col = _make_collection(_STORED_TWO_USERS)
    store = await _store_with_collection(col)

    results = await store.search("reset", user_id="user-b")

    assert [r["id"] for r in results] == ["b1"], f"user-b's search must not see user-a's chunk: {results}"


@pytest.mark.asyncio
async def test_search_combines_user_and_session_scope():
    col = _make_collection(_STORED_TWO_USERS)
    store = await _store_with_collection(col)

    # Right user, wrong session: no match.
    assert await store.search("reset", user_id="user-a", session_filter="s2") == []


# ---------------------------------------------------------------------------
# Tests: the old string-typed sentinel value is not a bypass (#16732 review)
# ---------------------------------------------------------------------------

_OLD_SENTINEL_TEXT = "__unscoped_all_users__"  # what UNSCOPED_ALL_USERS used to be


@pytest.mark.asyncio
async def test_a_user_literally_named_after_the_old_sentinel_text_stays_scoped():
    """A user_id/username equal to the OLD sentinel string must not unlock
    every user's chunks -- it is just an ordinary (if unlucky) string now,
    compared with `is`, never `==`, against the real sentinel object."""
    stored = _STORED_TWO_USERS + [
        {
            "id": "c1",
            "text": "reset my own thing",
            "session_id": "s3",
            "role": "user",
            "user_id": _OLD_SENTINEL_TEXT,
        }
    ]
    col = _make_collection(stored)
    store = await _store_with_collection(col)

    results = await store.search("reset", user_id=_OLD_SENTINEL_TEXT)

    assert [r["id"] for r in results] == ["c1"], (
        f"a user named after the old sentinel text must see only their own chunk, not " f"user-a's/user-b's: {results}"
    )


def test_old_sentinel_text_is_not_the_real_sentinel():
    assert _OLD_SENTINEL_TEXT != UNSCOPED_ALL_USERS
    assert _OLD_SENTINEL_TEXT is not UNSCOPED_ALL_USERS


# ---------------------------------------------------------------------------
# Tests: delete_session
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_session_removes_chunks():
    col = _make_collection(list(_STORED))
    store = await _store_with_collection(col)

    deleted = await store.delete_session("s1")

    assert deleted == 2  # Two chunks in session s1
    col.delete.assert_called_once()


@pytest.mark.asyncio
async def test_delete_session_empty_returns_zero():
    col = _make_collection([])
    store = await _store_with_collection(col)

    deleted = await store.delete_session("nonexistent-session")

    assert deleted == 0
    col.delete.assert_not_called()


@pytest.mark.asyncio
async def test_delete_session_rejects_empty_id():
    col = _make_collection()
    store = await _store_with_collection(col)

    with pytest.raises(ValueError, match="session_id cannot be empty"):
        await store.delete_session("")
