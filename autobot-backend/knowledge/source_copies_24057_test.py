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
from knowledge.source_copies import WATCH_SOURCE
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
    place = {"folder_id": "f1", "file_path": "/watched/report.txt", "source": WATCH_SOURCE}
    old = await kb.store_fact(SHARED, dict(place))
    assert await kb.document_of_watched_file("f1", "/watched/other.txt", "new") == "new"

    known = await kb.document_of_watched_file(place["folder_id"], place["file_path"], "new")
    assert known == old["fact_id"]
    await _push(kb, SHARED, doc_id=known, **place)
    assert kb.found == [SHARED], "the same text is not stored a second time"
    await _push(kb, B, C, doc_id=known, **place)
    assert kb.found == sorted([B, C])
    assert await kb.document_of_watched_file(place["folder_id"], place["file_path"], "new") == known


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


@pytest.mark.asyncio
async def test_a_long_text_pushed_again_without_an_id_goes_on_where_it_stopped(kb) -> None:
    """Else a text that takes longer than one time budget is never stored whole, and each try leaves a part."""
    store, tries = kb._add_document_internal, []

    async def stops_at_the_last(text, metadata, fact_id):
        tries.append(text)
        if text == C and tries.count(C) == 1:
            raise asyncio.TimeoutError
        return await store(text, metadata, fact_id)

    with patch.object(kb, "_add_document_internal", stops_at_the_last):
        first = await _push(kb, SHARED, B, C)
        assert (first["status"], first["chunks_stored"]) == ("partial", 2)
        again = await _push(kb, SHARED, B, C)
    assert (again["status"], again["document_id"]) == ("success", first["document_id"])
    assert kb.found == sorted([SHARED, B, C])


@pytest.mark.asyncio
async def test_the_rest_of_another_text_is_not_added_to_a_part(kb) -> None:
    first = await _push(kb, SHARED, B)
    await kb.delete_fact(chunk_fact_id(first["document_id"], 1))
    other = await _push(kb, SHARED, C)
    assert other["document_id"] != first["document_id"]
    assert kb.found == sorted([SHARED, SHARED, C])


@pytest.mark.asyncio
async def test_a_chunk_that_became_private_is_not_overwritten_by_another_person(kb) -> None:
    with caller_write_scope("alice", None, "user"):
        first = await _push(kb, SHARED, B, visibility="system")
    ids = first["fact_ids"]
    kb.rows[ids[0]]["metadata"]["visibility"] = "system"
    kb.rows[ids[1]]["metadata"]["visibility"] = "private"
    with caller_write_scope("bob", None, "user"):
        other = await _push(kb, SHARED, B)
    assert other["document_id"] != first["document_id"]
    assert kb.rows[ids[1]]["metadata"]["owner_id"] == "alice"


@pytest.mark.asyncio
@pytest.mark.parametrize("theirs", [{"owner_id": "alice"}, {"visibility": "private"}, {"source": "note"}])
async def test_an_entry_that_belongs_to_a_person_is_not_taken_over_by_a_file(kb, theirs) -> None:
    place = {"folder_id": "f1", "file_path": "/watched/report.txt", "source": WATCH_SOURCE}
    await kb.store_fact(SHARED, {**place, **theirs}, "earlier")
    assert await kb.document_of_watched_file("f1", "/watched/report.txt", "new") == "new"

    assert await kb.document_of_watched_file("f1", "/watched/report.txt", "earlier") not in ("earlier", "new")


@pytest.mark.asyncio
async def test_a_watched_document_with_one_private_part_is_left_alone_and_the_file_keeps_its_new_one(kb) -> None:
    place = {"folder_id": "f1", "file_path": "/watched/report.txt", "source": WATCH_SOURCE}
    await _push(kb, SHARED, B, doc_id="new", **place)
    kb.rows[chunk_fact_id("new", 1)]["metadata"]["visibility"] = "private"

    moved_to = await kb.document_of_watched_file("f1", "/watched/report.txt", "new")
    await _push(kb, C, doc_id=moved_to, **place)
    assert moved_to != "new" and kb.found == sorted([SHARED, B, C])
    assert await kb.document_of_watched_file("f1", "/watched/report.txt", "new") == moved_to


@pytest.mark.asyncio
@pytest.mark.parametrize("part", [0, 1])
@pytest.mark.parametrize("lost", ["file_path", "folder_id"])
async def test_a_persons_part_whose_path_was_changed_is_not_overwritten_by_the_file(kb, part, lost) -> None:
    place = {"folder_id": "f1", "file_path": "/watched/report.txt", "source": WATCH_SOURCE}
    await _push(kb, SHARED, B, doc_id="new", **place)
    theirs = kb.rows[chunk_fact_id("new", part)]["metadata"]
    del theirs[lost]
    theirs["owner_id"] = "alice"

    moved_to = await kb.document_of_watched_file("f1", "/watched/report.txt", "new")
    await _push(kb, C, "Two chairs.", doc_id=moved_to, **place)
    assert moved_to != "new" and kb.found == sorted([SHARED, B, C, "Two chairs."])


@pytest.mark.asyncio
async def test_a_persons_entry_under_the_files_new_id_is_not_overwritten(kb) -> None:
    await kb.store_fact(SHARED, {"owner_id": "alice"}, "new")  # nothing in it names the file any more
    assert await kb.document_of_watched_file("f1", "/watched/report.txt", "new") != "new"


@pytest.mark.asyncio
@pytest.mark.parametrize("shrank_to", [C, None], ids=["one-chunk", "first-chunk-deleted"])
async def test_a_persons_chunk_past_the_present_end_of_a_file_is_not_overwritten_when_it_grows(kb, shrank_to) -> None:
    place = {"folder_id": "f1", "file_path": "/watched/report.txt", "source": WATCH_SOURCE}
    if shrank_to:
        await _push(kb, shrank_to, doc_id="new", **place)
    await kb.store_fact(B, {"owner_id": "alice"}, chunk_fact_id("new", 1))
    assert await kb.document_of_watched_file("f1", "/watched/report.txt", "new") != "new"


@pytest.mark.asyncio
async def test_the_answer_names_the_document_itself_although_an_old_record_names_another(kb) -> None:
    await _push(kb, SHARED, B, doc_id="one")
    ids = {"first_fact_id": "other", "fact_ids": '["other", "one:chunk:1"]'}
    kb.redis_client.hset(ingest_module._record_key("one"), ids)
    assert (await _push(kb, SHARED, B, doc_id="one"))["fact_id"] == "one"


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [(SHARED,), (SHARED, B)], ids=["one-chunk", "several"])
async def test_a_document_that_grew_leaves_nothing_behind_when_it_shrinks_after_the_record_expired(kb, before) -> None:
    await _push(kb, *before, doc_id="one")
    await _push(kb, SHARED, B, C, "Three chairs.", doc_id="one")
    kb.redis_client.delete(ingest_module._record_key("one"))
    await _push(kb, SHARED, B, doc_id="one")
    assert kb.found == sorted([SHARED, B])


@pytest.mark.asyncio
async def test_another_persons_unfinished_document_is_not_continued(kb) -> None:
    with caller_write_scope("alice", None, "user"):
        first = await _push(kb, SHARED, B)
    for row in kb.rows.values():
        row["metadata"]["visibility"] = "system"  # readable by everyone
    kb.redis_client.hset(ingest_module._record_key(first["document_id"]), {"status": "partial", "chunks_stored": 1})
    with caller_write_scope("bob", None, "user"):
        await _push(kb, SHARED, B)
    assert kb.rows[chunk_fact_id(first["document_id"], 1)]["metadata"]["owner_id"] == "alice"


@pytest.mark.asyncio
@pytest.mark.parametrize("shorter", [(C,), (C, "Two chairs.")], ids=["one-chunk", "several"])
async def test_a_shorter_version_that_fails_leaves_the_earlier_one_whole(kb, shorter) -> None:
    before = (SHARED, B, "Three chairs.")
    await _push(kb, *before, doc_id="one")

    async def fails(*_args, **_kwargs):
        raise RuntimeError("database away")

    with patch.object(fact_store, "persist_fact", fails):
        assert (await _push(kb, *shorter, doc_id="one"))["status"] == "error"
    assert sorted(row["content"] for row in kb.rows.values()) == sorted(before)

    assert (await _push(kb, *shorter, doc_id="one"))["status"] == "success"
    assert kb.found == sorted(shorter)


@pytest.mark.asyncio
async def test_a_cut_off_replacement_is_not_taken_for_the_earlier_text(kb) -> None:
    await _push(kb, SHARED, B, doc_id="one")
    store = kb._add_document_internal

    async def cut_off_after_the_first(text, metadata, fact_id):
        await store(text, metadata, fact_id)
        raise asyncio.CancelledError

    with patch.object(kb, "_add_document_internal", cut_off_after_the_first), pytest.raises(asyncio.CancelledError):
        await _push(kb, C, "Two chairs.", doc_id="one")
    assert (await _push(kb, SHARED, B, doc_id="one"))["status"] == "success"
    assert kb.found == sorted([SHARED, B])


@pytest.mark.asyncio
async def test_the_chunks_of_a_document_with_a_unique_key_are_all_stored(kb) -> None:
    await _push(kb, SHARED, B, doc_id="one", unique_key="k")
    assert kb.found == sorted([SHARED, B])
