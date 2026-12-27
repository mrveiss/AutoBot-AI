# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A passage several sources hold stays with each of them, whatever happens to the others (#24057)."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

import knowledge.document_ingest as ingest_module
from background_vectorization import PENDING_SET_KEY
from knowledge import fact_store
from knowledge.document_ingest import chunk_fact_id
from knowledge.write_scope import caller_write_scope
from tests.helpers._searchable_kb import searchable_kb

SHARED, B, C = "The relay restarts at three.", "Lunch is at noon.", "The door is blue."


@pytest.fixture
def kb():
    with searchable_kb() as ready:
        yield ready


async def _push(kb, *chunks: str, doc_id: str | None = None, **metadata) -> dict:
    return await kb.add_document("\n\n".join(chunks), metadata, doc_id=doc_id)


def _titles(kb, text: str) -> list[str]:
    return sorted(row["metadata"]["title"] for row in kb.rows.values() if row["content"] == text)


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["two", None], ids=["named", "without-an-id"])
@pytest.mark.parametrize("change", ["corrected", "shortened", "deleted"])
async def test_a_shared_passage_stays_with_the_other_document(kb, second, change) -> None:
    await _push(kb, B, SHARED, doc_id="one", title="One")
    result = await _push(kb, SHARED, C, doc_id=second, title="Two")
    assert result["status"] == "success" and _titles(kb, SHARED) == ["One", "Two"]

    if change == "corrected":
        await _push(kb, B, "The relay restarts at four.", doc_id="one", title="One")
    elif change == "shortened":
        await _push(kb, B, doc_id="one", title="One")
    else:
        for index in range(2):
            await kb.delete_fact(chunk_fact_id("one", index))

    assert _titles(kb, SHARED) == ["Two"] and SHARED in kb.found


@pytest.mark.asyncio
async def test_a_note_with_the_words_of_a_document_outlives_them_there(kb) -> None:
    await _push(kb, SHARED, doc_id="one")
    note = await kb.store_fact(SHARED, {}, "note")
    await _push(kb, B, doc_id="one")
    assert note["status"] == "success" and kb.found == sorted([SHARED, B])


@pytest.mark.asyncio
@pytest.mark.parametrize("chunks", [(SHARED,), (SHARED, B)], ids=["one-chunk", "several"])
async def test_a_document_pushed_again_without_an_id_is_not_stored_twice(kb, chunks) -> None:
    first = await _push(kb, *chunks)
    again = await _push(kb, *chunks)
    assert again["fact_id"] == first["fact_id"] and kb.found == sorted(chunks)
    if len(chunks) > 1:
        assert again["duplicate_chunks"] == list(enumerate(first["fact_ids"]))


@pytest.mark.asyncio
async def test_a_document_without_an_id_is_not_taken_for_a_named_one(kb) -> None:
    await _push(kb, SHARED, B, doc_id="one")
    other = await _push(kb, SHARED, B)
    await _push(kb, C, B, doc_id="one")
    assert other["document_id"] != "one" and SHARED in kb.found


@pytest.mark.asyncio
async def test_the_rest_of_a_document_without_an_id_stays_unnamed(kb) -> None:
    digest = ingest_module.content_digest("\n\n".join([SHARED, B]))
    for unnamed in (True, False):
        extra = ingest_module._extra(digest, "d", ["d"], not unnamed)
        await ingest_module._write_record(kb, "d", ingest_module.OperationOutcome.PARTIAL, 1, 2, extra)
        assert await ingest_module._is_named(kb, "d", digest) is not unnamed
    assert await ingest_module._is_named(kb, "d", "another text") is True


@pytest.mark.asyncio
async def test_another_persons_identical_document_is_never_named(kb) -> None:
    """The read rule of #18122 holds for whole documents too."""
    ids = {}
    for person in ("alice", "bob", "alice"):
        with caller_write_scope(person, None, "user"):
            ids.setdefault(person, set()).add((await _push(kb, SHARED, B))["document_id"])
    assert len(ids["alice"]) == len(ids["bob"]) == 1 and ids["alice"] != ids["bob"]


@pytest.mark.asyncio
async def test_a_deleted_document_pushed_again_is_stored_although_its_record_says_it_is_there(kb) -> None:
    await _push(kb, SHARED, B, doc_id="one")
    for index in range(2):
        await kb.delete_fact(chunk_fact_id("one", index))
    assert (await _push(kb, SHARED, B, doc_id="one"))["status"] == "success"
    assert kb.found == sorted([SHARED, B])


@pytest.mark.asyncio
async def test_an_entry_from_before_files_had_names_is_taken_over(kb) -> None:
    place = {"folder_id": "f1", "file_path": "/watched/report.txt"}
    old = await kb.store_fact(SHARED, dict(place))
    assert await kb.document_of_watched_file("f1", "/watched/other.txt") is None

    known = await kb.document_of_watched_file(place["folder_id"], place["file_path"])
    assert known == old["fact_id"]
    await _push(kb, SHARED, doc_id=known, **place)
    assert kb.found == [SHARED], "the same text is not stored a second time"
    await _push(kb, B, C, doc_id=known, **place)
    assert kb.found == sorted([B, C])
    assert await kb.document_of_watched_file(place["folder_id"], place["file_path"]) == known


@pytest.mark.asyncio
@pytest.mark.parametrize("shorter", [(C,), (C, "Two chairs.")], ids=["one-chunk", "several"])
async def test_a_shorter_version_leaves_nothing_behind_after_the_record_expired(kb, shorter) -> None:
    await _push(kb, SHARED, B, "Three chairs.", doc_id="one")
    kb.redis_client.delete(ingest_module._record_key("one"))
    await _push(kb, *shorter, doc_id="one")
    assert kb.found == sorted(shorter)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError("database away"), asyncio.CancelledError()], ids=["error", "cut-off"])
async def test_a_failed_replacement_keeps_the_earlier_text_and_queues_it_for_search(kb, failure) -> None:
    await kb.store_fact(SHARED, {}, "one")

    async def fails(*_args, **_kwargs):
        raise failure

    with patch.object(fact_store, "persist_fact", fails):
        if isinstance(failure, asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await kb.store_fact(B, {}, "one")
        else:
            assert (await kb.store_fact(B, {}, "one"))["status"] == "error"

    assert kb.rows["one"]["content"] == SHARED
    assert kb.redis_client.sets[PENDING_SET_KEY] == {"one"}
