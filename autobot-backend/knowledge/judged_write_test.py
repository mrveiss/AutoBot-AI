# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A write that names the row it judged is refused once the row holds something else (#24106)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from knowledge import fact_store
from knowledge.judged_write import (
    FactChanged,
    is_judged,
    metadata_to_update,
    only_as_judged,
    read_judged,
    serve_stored_row,
)
from models.knowledge_fact import KnowledgeFact
from testkit.fake_async_session import FakeAsyncSession

_ROW = {"content": "old", "metadata": {"updated_at": "2027-01-02T00:00:00+00:00"}, "content_hash": "h1"}


class _Session(FakeAsyncSession):
    """Notes whether a row was read under its lock."""

    locked: list = []

    async def get(self, entity, ident, *, with_for_update=None, **kwargs):
        self.locked.append(bool(with_for_update))
        return await super().get(entity, ident, with_for_update=with_for_update, **kwargs)


@pytest.fixture
def stored(monkeypatch):
    row = KnowledgeFact(id="f", content="old", metadata_json=dict(_ROW["metadata"]), content_hash="h1")
    session = _Session(rows={(KnowledgeFact, "f"): row})
    session.locked = []
    monkeypatch.setattr(fact_store, "get_async_session_factory", lambda: lambda: session)
    monkeypatch.setattr(fact_store, "_note_for_embedding_switch", AsyncMock())
    return session


@pytest.mark.parametrize("write", ["update_fact", "persist_fact"])
@pytest.mark.parametrize("judged", [{**_ROW, "content": "older"}, {**_ROW, "metadata": {}}, None])
async def test_a_row_that_is_not_the_judged_one_is_left_alone(stored, write, judged):
    with only_as_judged({"f": judged}), pytest.raises(FactChanged):
        await getattr(fact_store, write)("f", "new", {})

    assert stored.rows[(KnowledgeFact, "f")].content == "old"
    assert (stored.commits, stored.locked) == (0, [True])


@pytest.mark.parametrize("write", ["update_fact", "persist_fact"])
async def test_the_judged_row_is_written_under_its_lock(stored, write):
    with only_as_judged({"f": await fact_store.load_fact("f")}):
        assert await getattr(fact_store, write)("f", "new", {}) is True

    assert stored.rows[(KnowledgeFact, "f")].content == "new"
    assert stored.locked == [False, True]  # the read, then the write


async def test_a_write_of_another_fact_or_outside_the_block_is_unconditional(stored):
    with only_as_judged({"other": None}):
        assert await fact_store.update_fact("f", "new", {}) is True
    with only_as_judged({"f": None}):
        assert is_judged("f")
    assert not is_judged("f")
    assert await fact_store.update_fact("f", "newer", {}) is True
    assert stored.locked == [False, False]


def _kb(content="old", raw='{"updated_at": "2027-01-02T00:00:00+00:00"}', metadata=None):
    decoded = {"content": content, **({} if raw is None else {"metadata": raw})}
    answer = (decoded, _ROW["metadata"] if metadata is None else metadata)
    return SimpleNamespace(_read_fact_for_write=AsyncMock(return_value=answer))


_AGREES = _kb()
_UNREADABLE = _kb(raw="{broken", metadata={})
_ANOTHER_TEXT = _kb(content="reverted")
_BEHIND = _kb(raw="{}", metadata={"updated_at": "2027-01-01T00:00:00+00:00"})
_EMPTY = _kb(raw="{}", metadata={})
_FROM_THE_ROW = _kb(raw=None)


@pytest.mark.parametrize(
    "kb,row,metadata",
    [
        (_AGREES, _ROW, _ROW["metadata"]),
        (_FROM_THE_ROW, _ROW, _ROW["metadata"]),
        (_AGREES, None, _ROW["metadata"]),
        (_UNREADABLE, _ROW, None),
        (_UNREADABLE, None, None),
        (_ANOTHER_TEXT, _ROW, None),
        (_BEHIND, _ROW, None),
        (_EMPTY, _ROW, None),
        (_kb(raw="[]", metadata=[]), None, None),
    ],
    ids=["agrees", "row-only", "copy-only", "broken", "broken-no-row", "text", "behind", "empty", "no-object"],
)
async def test_metadata_that_cannot_be_trusted_is_none(monkeypatch, kb, row, metadata):
    monkeypatch.setattr(fact_store, "load_fact", AsyncMock(return_value=row))

    fact = await read_judged(kb, "f")

    assert (fact.metadata, fact.row) == (metadata, row)


_COPY = {"visibility": "system", "tags": ["mine"], "shared_by": "someone"}
_NEWER = {**_ROW, "metadata": {"visibility": "private", "tags": ["generated"], "node": "n1"}}
_BOTH = {"visibility": "private", "tags": ["mine"], "shared_by": "someone", "node": "n1"}


async def test_the_row_decides_and_what_only_the_copy_holds_stays(monkeypatch):
    monkeypatch.setattr(fact_store, "load_fact", AsyncMock(return_value=_NEWER))

    assert (await read_judged(_kb(raw="{}", metadata=_COPY), "f")).metadata == _BOTH
    with only_as_judged({"f": _NEWER, "no row": None}):
        assert metadata_to_update("f", _COPY) == _BOTH
        assert metadata_to_update("no row", _COPY) == _COPY
        assert metadata_to_update("other", _COPY) == _COPY
    assert metadata_to_update("f", _COPY) == _COPY


async def test_a_fact_that_is_nowhere_is_none(monkeypatch):
    monkeypatch.setattr(fact_store, "load_fact", AsyncMock(return_value=None))

    assert await read_judged(SimpleNamespace(_read_fact_for_write=AsyncMock(return_value=None)), "f") is None


async def test_the_row_is_served_again_although_the_vector_delete_fails(stored):
    kb = SimpleNamespace(
        _delete_fact_from_vector_store=AsyncMock(side_effect=ConnectionError),
        _project_fact_to_redis=AsyncMock(),
        redis_client=MagicMock(),
    )

    await serve_stored_row(kb, "f")

    kb._project_fact_to_redis.assert_awaited_once_with("f", "old", _ROW["metadata"])
    kb.redis_client.sadd.assert_called_once()
