# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An entry a signed-in person adds by hand is theirs; without an owner a private one was given to nobody (#24012)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api import knowledge as mod
from api.schemas_knowledge import AddFactsRequest, AddUrlRequest
from knowledge.entry_access import entry_write_scope, private_to_nobody
from knowledge.ownership import KnowledgeOwnership
from knowledge.write_scope import caller_write_scope, current_caller_write
from tests.helpers._storing_kb import StoringFakeKB

ALICE = {"user_id": "alice", "role": "admin"}
TEXT = {"text": "The relay restarts at three.", "title": "Relay"}
ROUTES = {
    "facts": lambda: (mod.add_facts_to_knowledge, AddFactsRequest(content="The relay restarts at three.")),
    "url": lambda: (mod.add_url_to_knowledge, AddUrlRequest(url="https://example.invalid/relay")),
    "add_text": lambda: (mod.add_text_to_knowledge, dict(TEXT)),
    "add_document": lambda: (mod.add_document_to_knowledge, dict(TEXT)),
}


async def _add(route, body, user=ALICE, **result) -> dict:
    """What *route* stores and answers for *body*, sent by *user*, and the person whose write it is."""
    stored = {}

    async def add_document(_content, metadata, **_resume):  # a part-stored text is gone on with (#24013)
        caller = current_caller_write()
        stored.update(metadata=metadata, written_by=caller and caller.user_id)
        return {"status": "success", "fact_id": "f1", **result}

    middleware = MagicMock()
    middleware.get_user_from_request.return_value = user
    with (
        patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=MagicMock(add_document=add_document))),
        patch.object(mod, "get_auth_middleware", return_value=middleware),
        patch.object(mod, "_fetch_and_extract_url", AsyncMock(return_value=("page text", "Page"))),
        patch.object(mod, "audit_record", MagicMock()),
    ):
        answer = await route(admin_check=True, request=body, req=SimpleNamespace(app=None, client=None))
    return {**stored, "answer": answer.model_dump()}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ROUTES)
async def test_an_added_entry_is_given_to_its_author_and_to_nobody_else(name) -> None:
    stored = await _add(*ROUTES[name]())
    metadata = stored["metadata"]
    ownership = KnowledgeOwnership(MagicMock())

    assert (metadata["owner_id"], stored["written_by"]) == ("alice", "alice")
    assert await ownership.check_access("f1", "alice", metadata) is True
    assert await ownership.check_access("f1", "bob", metadata) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ROUTES)
@pytest.mark.parametrize(
    "result",
    [{"status": "duplicate"}, {"duplicate_chunks": [(0, "f1"), (1, "f2")], "chunks_stored": 2, "chunks_total": 2}],
)
async def test_a_repeat_is_not_reported_as_added(name, result) -> None:
    """The stored entry keeps its access, whatever the repeat chose, so its author has to be told."""

    def said(answer) -> bool:
        return answer["status"] == "duplicate"

    repeat = (await _add(*ROUTES[name](), **result))["answer"]
    assert said(repeat) and "already stored; the entry keeps the access it has" in repeat["message"]
    part = (await _add(*ROUTES[name](), duplicate_chunks=[(0, "f1")], chunks_stored=2, chunks_total=2))["answer"]
    assert not said(part) and part["reused_parts"] == 1
    assert "1 of 2 parts were already stored" in part["message"]
    first = (await _add(*ROUTES[name]()))["answer"]
    assert not said(first) and "already" not in first["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ROUTES)
async def test_an_entry_stored_in_part_says_how_much_of_it_is_stored(name) -> None:
    """It was reported as added, so nobody learned that the rest is missing (#24026)."""
    counts = {"chunks_stored": 2, "chunks_total": 5}
    answer = (await _add(*ROUTES[name](), status="partial", fact_ids=["f1", "f2"], **counts))["answer"]
    assert {key: answer[key] for key in ("status", *counts)} == {"status": "partial", **counts}
    assert "At least 2 of 5 parts are stored; add the same content again" in answer["message"]


@pytest.mark.asyncio
async def test_an_owner_the_request_names_stays() -> None:
    stored = await _add(mod.add_text_to_knowledge, {**TEXT, "owner_id": "carol"})
    assert stored["metadata"]["owner_id"] == "carol"


@pytest.mark.asyncio
async def test_a_repeat_for_another_owner_stores_no_second_copy() -> None:
    """An administrator may not read that person's private entry, but the repeat must still find it."""
    carols = {"owner_id": "carol", "visibility": "private"}
    with StoringFakeKB().rows_patched() as kb:
        nobodys = await kb.store_fact(TEXT["text"], {})  # carol may not read this one, so it's no answer for her
        answers = []
        for _ in range(2):
            with entry_write_scope(carols, ALICE):
                answers.append(await kb.store_fact(TEXT["text"], dict(carols)))
    assert [a["status"] for a in answers] == ["success", "duplicate"]
    assert answers[0]["fact_id"] == answers[1]["fact_id"] != nobodys["fact_id"]


@pytest.mark.asyncio
async def test_nothing_is_stored_without_a_signed_in_user() -> None:
    with pytest.raises(HTTPException) as refused:
        await _add(*ROUTES["facts"](), user=None)
    assert refused.value.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("access_level", ["general", "autobot"])
async def test_private_with_an_access_level_everyone_may_read_is_refused(access_level) -> None:
    with pytest.raises(HTTPException) as refused:
        await _add(mod.add_text_to_knowledge, {**TEXT, "access_level": access_level, "visibility": "private"})
    assert refused.value.status_code == 400
    assert access_level in refused.value.detail and "private" in refused.value.detail

    for chosen in ({"visibility": "system"}, {}):
        stored = await _add(mod.add_text_to_knowledge, {**TEXT, "access_level": access_level, **chosen})
        assert (stored["metadata"]["access_level"], stored["metadata"]["visibility"]) == (access_level, "system")


@pytest.mark.asyncio
async def test_facts_stores_the_choices_of_the_upload_form() -> None:
    async def stored(**chosen) -> tuple:
        metadata = (await _add(mod.add_facts_to_knowledge, AddFactsRequest(content="x", **chosen)))["metadata"]
        return metadata["access_level"], metadata["visibility"]

    assert await stored() == ("user", "private")
    assert await stored(access_level="user", visibility="system") == ("user", "system")
    assert await stored(access_level="general") == ("general", "system")
    with pytest.raises(HTTPException) as refused:
        await stored(access_level="general", visibility="private")
    assert refused.value.status_code == 400 and "can be read by everyone" in refused.value.detail


@pytest.mark.parametrize("chosen", [{"access_level": "everyone"}, {"visibility": "shared"}, {"visibility": ""}])
def test_facts_takes_no_choice_it_cannot_store(chosen) -> None:
    """A shared entry needs the people it is shared with, and this request has no field for them."""
    with pytest.raises(ValidationError):
        AddFactsRequest(content="x", **chosen)


@pytest.mark.asyncio
async def test_an_owned_entry_is_not_answered_by_one_that_nobody_owns() -> None:
    """Otherwise its author is told that it exists already, and still can't read it."""
    mine = {"owner_id": "alice"}
    with StoringFakeKB().rows_patched() as kb:
        nobodys = await kb.store_fact(TEXT["text"], {})
        with caller_write_scope("alice", None, "admin"):
            first = await kb.store_fact(TEXT["text"], dict(mine))
            again = await kb.store_fact(TEXT["text"], dict(mine))

    assert first["status"] == "success" and first["fact_id"] != nobodys["fact_id"]
    assert (again["status"], again["fact_id"]) == ("duplicate", first["fact_id"])


NOBODYS = [
    {},
    {"visibility": "private"},
    {"board_id": "b1"},
    {"user_id": "alice"},
    {"visibility": "organization"},
    {"visibility": "private", "organization_id": "o1", "group_ids": ["g1"], "shared_with": ["bob"]},
    {"visibility": "shared", "shared_with": "[]"},
    {"visibility": "System"},
    {"access_level": "General"},
]
SOMEBODYS = [
    {"owner_id": "alice"},
    {"visibility": "system"},
    {"visibility": "public"},
    {"access_level": "general"},
    {"access_level": "autobot"},
    {"visibility": "organization", "organization_id": "o1"},
    {"visibility": "group", "group_ids": "g1,g2"},
    {"visibility": "shared", "shared_with": ["alice"]},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", NOBODYS + SOMEBODYS, ids=str)
async def test_the_count_says_what_the_access_check_does(metadata) -> None:
    """Alice belongs to every group and organisation here, so what is refused to her is given to nobody."""
    given = await KnowledgeOwnership(MagicMock()).check_access("f1", "alice", metadata, "o1", ["g1", "g2"])

    assert given is (metadata in SOMEBODYS)
    assert private_to_nobody([{"metadata": metadata}])["total"] == (0 if given else 1)


def test_the_count_is_split_by_category() -> None:
    facts = [{"metadata": {"category": "notes"}}, {"metadata": {"category": "notes"}}, {"metadata": None}]
    assert private_to_nobody(facts) == {"total": 3, "by_category": {"notes": 2, "-": 1}}


@pytest.mark.asyncio
async def test_a_page_whose_body_times_out_is_a_failed_fetch() -> None:
    """#24260: the body is read to the end now, so the total timeout can end it."""
    with patch("autobot_shared.security.ssrf_guard.pinned_request_with_redirects", MagicMock(side_effect=TimeoutError)):
        with pytest.raises(HTTPException) as refused:
            await mod._fetch_and_extract_url("https://example.com/p", "")

    assert (refused.value.status_code, refused.value.detail) == (400, "Failed to fetch URL")
