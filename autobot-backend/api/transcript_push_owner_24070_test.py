# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A transcript segment pushed into the knowledge base belongs to the person who pushed it (#24070)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import transcripts as mod
from api.schemas_transcripts import TranscriptKBPushRequest
from knowledge.documents import DocumentsMixin
from knowledge.search_filters import filter_for_user_id
from tests.helpers._storing_kb import StoringFakeKB

ALICE = {"user_id": "alice", "role": "user"}
ADMIN = {"user_id": "root", "role": "admin"}
SAID = "The relay restarts at three."


class _KB(StoringFakeKB, DocumentsMixin):
    """The real ``add_document`` and ``store_fact`` over rows in memory."""


@pytest.fixture
def kb():
    with (
        patch("knowledge.document_ingest.chunk_plain_text", lambda text, _tokens: [text]),
        patch.object(mod, "_load_recording", AsyncMock()),
        patch("api.knowledge.audit_record") as audited,
        _KB().rows_patched() as ready,
    ):
        ready.audited = audited
        with patch.object(mod, "get_knowledge_base", AsyncMock(return_value=ready)):
            yield ready


async def _push(user: dict, text: str = SAID):
    request = TranscriptKBPushRequest(segment_text=text, speaker="Ann")
    raw = SimpleNamespace(client=None, app=SimpleNamespace(state=None))
    return await mod.push_transcript_to_kb("7", request, raw, user)


@pytest.mark.asyncio
@pytest.mark.parametrize("person", [ALICE, ADMIN], ids=["ordinary", "administrator"])
async def test_a_pushed_segment_is_given_to_its_person_and_to_no_other(kb, person) -> None:
    reply = await _push(person)
    metadata = kb.rows[reply.doc_id]["metadata"]
    assert (metadata["owner_id"], metadata["source_type"]) == (person["user_id"], "transcript")
    found = [{"id": reply.doc_id, "metadata": metadata}]  # what search finds, before it leaves out what is not theirs
    assert await filter_for_user_id(found, kb, person["user_id"], None) == found
    assert await filter_for_user_id(found, kb, "bob", None) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("person", [ALICE, ADMIN], ids=["ordinary", "administrator"])
async def test_a_segment_pushed_again_is_answered_with_the_entry_it_is_stored_as(kb, person) -> None:
    first, again = await _push(person), await _push(person)
    assert (again.success, again.doc_id, len(kb.rows)) == (True, first.doc_id, 1)


@pytest.mark.asyncio
async def test_a_segment_stored_without_an_owner_before_stays_as_it_is(kb) -> None:
    await kb.store_fact(SAID, {"source_type": "transcript", "user_id": "alice"}, "earlier")
    before = {**kb.rows["earlier"], "metadata": dict(kb.rows["earlier"]["metadata"])}
    reply = await _push(ALICE)
    assert reply.success and reply.doc_id != "earlier" and kb.rows["earlier"] == before


@pytest.mark.asyncio
async def test_a_push_is_audited_for_its_person(kb) -> None:
    reply = await _push(ALICE)
    entry = kb.audited.call_args.kwargs
    assert (entry["user_id"], entry["resource_id"], entry["outcome"]) == ("alice", reply.doc_id, "success")


@pytest.mark.asyncio
async def test_a_push_without_a_user_id_is_refused_and_stores_nothing(kb) -> None:
    with pytest.raises(HTTPException) as refused:
        await _push({"username": "somebody"})
    assert (refused.value.status_code, kb.rows) == (401, {})
