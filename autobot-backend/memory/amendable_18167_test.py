# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An amended memory starts from its whole text and cannot be lost on the way (#18167)."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import memory_privacy as mp
from memory import verbatim_store
from memory.amendable import AMEND_MAX_CHARS, listed_text
from memory.verbatim_store import VerbatimStore

_LONG = "word " * 100
_ROW = {"memory_id": "v1", "store": "verbatim", "provenance": {}, **listed_text(_LONG, _LONG)}
_ADMIN = {"user_id": "u-admin", "username": "admin", "role": "admin"}


def _verbatim(text: str) -> tuple:
    collection = AsyncMock()
    collection.get.return_value = {"ids": ["chunk-1"], "documents": [text], "metadatas": [{"user_id": "u-1"}]}
    store = AsyncMock()
    store._get_collection = AsyncMock(return_value=collection)
    return store, patch("memory.verbatim_store.get_verbatim_store", AsyncMock(return_value=store))


def test_a_long_memory_is_edited_from_its_whole_text_not_the_preview():
    stored = "word " * 100

    fields = listed_text(stored, stored)

    assert fields["content"] == stored[:300]
    assert fields["editable_content"] == stored


def test_a_working_memory_offers_its_content_field_not_the_whole_record():
    fields = listed_text({"user_id": "u-1", "content": "note"}, "note")

    assert fields == {"content": "note", "editable": True}


@pytest.mark.parametrize("stored", [None, "", {"nested": 1}, "x" * (AMEND_MAX_CHARS + 1)])
def test_no_edit_is_offered_where_an_amend_cannot_keep_the_text(stored):
    fields = listed_text("record", stored)

    assert fields["editable"] is False
    assert "editable_content" not in fields


@pytest.mark.asyncio
async def test_a_failed_amend_never_deletes_the_old_text():
    collection = AsyncMock()
    collection.update.side_effect = RuntimeError("write refused")
    store = VerbatimStore()
    store._get_collection = AsyncMock(return_value=collection)
    store._deindex_symbolic = AsyncMock()

    with pytest.raises(RuntimeError):
        await store.replace_text("chunk-1", "new", {"user_id": "u-1"}, "old")

    collection.delete.assert_not_called()
    collection.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("target", "user_id", "own"), [(None, "u-admin", True), ("u-other", "u-other", False)])
async def test_only_the_callers_own_rows_carry_more_than_the_preview(target, user_id, own):
    listing = AsyncMock(return_value=[dict(_ROW)])
    export = AsyncMock(return_value={"memories": [dict(_ROW)]})
    args = {"request": object(), "target_user_id": target, "current_user": _ADMIN}
    with (
        patch.object(mp, "_resolve_target_user", AsyncMock(return_value=user_id)),
        patch("memory.transparency.list_user_memories", listing),
        patch("memory.transparency.export_user_memory", export),
        patch.object(mp, "audit_log", AsyncMock()),
    ):
        listed = (await mp.list_memories(**args))["memories"][0]
        exported = json.loads((await mp.export_memory(**args)).body)["memories"][0]

    for row in (listed, exported):
        assert row["content"] == _LONG[:300]
        assert ("editable_content" in row) is own
        assert ("editable" in row) is own


@pytest.mark.asyncio
async def test_a_failed_amend_puts_the_old_words_back_into_the_index(monkeypatch):
    monkeypatch.setattr(verbatim_store, "_SYMBOLIC_INDEX_ENABLED", True)
    collection = AsyncMock()
    collection.update.side_effect = RuntimeError("write refused")
    store = VerbatimStore()
    store._get_collection = AsyncMock(return_value=collection)
    store._deindex_symbolic = AsyncMock()
    store._index_symbolic = AsyncMock()

    with pytest.raises(RuntimeError):
        await store.replace_text("chunk-1", "new", {}, "old")

    store._index_symbolic.assert_awaited_once_with("chunk-1", "old")


@pytest.mark.asyncio
@pytest.mark.parametrize("previous", [None, "old"])
async def test_a_verbatim_amend_goes_through_replace_text(previous):
    store, patched = _verbatim("old")
    with patched:
        assert await mp._amend_verbatim("u-1", "chunk-1", "new", previous) is True

    store.replace_text.assert_awaited_once_with("chunk-1", "new", {"user_id": "u-1"}, "old")


@pytest.mark.asyncio
async def test_a_verbatim_memory_changed_since_it_was_read_is_not_overwritten():
    store, patched = _verbatim("changed elsewhere")
    with patched, pytest.raises(HTTPException) as refusal:
        await mp._amend_verbatim("u-1", "chunk-1", "new", "old")

    assert refusal.value.status_code == 409
    store.replace_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_working_memory_changed_since_it_was_read_is_not_overwritten():
    redis = AsyncMock()
    redis.get.return_value = json.dumps({"user_id": "u-1", "content": "changed elsewhere"})
    with patch("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=redis)):
        with pytest.raises(HTTPException) as refusal:
            await mp._amend_working_memory("u-1", "autobot:session:s1:memory:k", "new", "old")

    assert refusal.value.status_code == 409
    redis.set.assert_not_awaited()
    redis.setex.assert_not_awaited()
