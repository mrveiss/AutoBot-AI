# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The session-fact routes over the real fact readers (#14047, #547, #17722).

``get_facts_by_session`` answers with fact ids; the facts are then loaded by the batch reader and read through
the caller's visibility. Only Redis is scripted.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api.chat_knowledge_session_facts import get_session_facts, preserve_session_facts
from api.schemas_knowledge import MarkFactsPreservedRequest
from constants.threshold_constants import CategoryDefaults
from knowledge.bulk import BulkOperationsMixin
from knowledge.facts import FactsMixin
from knowledge.ownership import KnowledgeOwnership

SESSION = "session-1"
ALICE = {"username": "alice", "user_id": "alice", "role": "user"}


class _Redis:
    def __init__(self, facts: dict):
        self.facts = facts

    def smembers(self, _key):
        return {fact_id.encode() for fact_id in self.facts}

    def hgetall(self, key):
        metadata = self.facts.get(key.removeprefix("fact:"))
        if metadata is None:
            return {}
        return {b"content": b"hi", b"metadata": json.dumps(metadata).encode(), b"timestamp": b"then"}

    def get(self, _key):
        return SESSION.encode()


class _KB(BulkOperationsMixin, FactsMixin):
    def __init__(self, facts: dict):
        self.redis_client = _Redis(facts)
        self.ownership_manager = KnowledgeOwnership(None)
        self.update_fact = AsyncMock(return_value={"status": "success"})


def _mine(**extra) -> dict:
    return {"owner_id": "alice", "visibility": "private", **extra}


def _theirs() -> dict:
    return {"owner_id": "bob", "visibility": "private"}


def _request(kb, reason: str = "owner_match", chat_id: str = SESSION):
    """A request the router's chat check let through for *reason*."""
    access = {"authorized": True, "reason": reason, "chat_id": chat_id}
    app = SimpleNamespace(state=SimpleNamespace(knowledge_base=kb))
    return SimpleNamespace(app=app, state=SimpleNamespace(chat_access=access))


@pytest.mark.asyncio
async def test_a_chat_with_facts_lists_those_the_caller_may_read():
    kb = _KB({"f1": _mine(), "f2": _theirs(), "f3": _mine(category="security")})

    result = await get_session_facts(SESSION, _request(kb), ALICE)

    assert [(fact["id"], fact["category"]) for fact in result["facts"]] == [
        ("f1", CategoryDefaults.GENERAL),
        ("f3", "security"),
    ]
    assert result["fact_count"] == 2 and result["facts"][0]["full_content"] == "hi"
    assert result["facts"][0]["created_at"] == "then"


@pytest.mark.asyncio
async def test_a_list_that_cannot_be_read_is_an_error_and_not_an_empty_list():
    """#24142: the delete dialog showed "no facts" for a chat whose facts were about to be deleted."""
    kb = _KB({"f1": _mine()})
    kb.redis_client.smembers = MagicMock(side_effect=ConnectionError("gone"))

    with pytest.raises(HTTPException) as refused:
        await get_session_facts(SESSION, _request(kb), ALICE)

    assert refused.value.status_code == 500
    assert await kb.get_facts_by_session(SESSION) == [], "the other callers keep their answer"


@pytest.mark.asyncio
async def test_preserve_takes_the_listed_ids_and_answers_an_unreadable_one_as_missing():
    kb = _KB({"f1": _mine(), "f2": _theirs()})
    body = MarkFactsPreservedRequest(fact_ids=["f1", "f2"])

    result = await preserve_session_facts(SESSION, _request(kb), body, ALICE)

    assert (result["updated_count"], result["failed_count"]) == (1, 1)
    assert result["errors"] == ["Fact f2 not found"]
    kb.update_fact.assert_awaited_once()
    assert kb.update_fact.await_args.kwargs["fact_id"] == "f1"


BOB = {"username": "bob", "user_id": "bob", "role": "user"}
ADMIN = {"username": "root", "user_id": "root", "role": "admin"}


def _ownerless(**extra) -> dict:
    return {"source_session_id": SESSION, "source_type": "chat", **extra}


async def _unmark(metadata: dict, user: dict, **request) -> tuple:
    kb = _KB({"f1": metadata})
    body = MarkFactsPreservedRequest(fact_ids=["f1"], preserve=False)
    result = await preserve_session_facts(SESSION, _request(kb, **request), body, user)
    assert result["updated_count"] == kb.update_fact.await_count
    assert result["updated_count"] + result["failed_count"] == 1
    return result["updated_count"], result["errors"]


@pytest.fixture(autouse=True)
def delete_route_gate(monkeypatch):
    """The delete route's gate, refusing; ``chat_knowledge_ownership_17722_test`` runs the real one in each mode."""
    gate = AsyncMock(side_effect=HTTPException(status_code=403, detail="no"))
    monkeypatch.setattr("api.chat_knowledge_session_facts.validate_session_owner", gate)
    return gate


REFUSED = ["Fact f1 cannot be changed by this account"]
MISSING = ["Fact f1 not found"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metadata, user, request_, expected",
    [
        (_mine(source_session_id=SESSION), ALICE, {}, (1, None)),
        (_mine(visibility="system"), ADMIN, {"reason": "admin"}, (1, None)),
        (_mine(visibility="system"), BOB, {"reason": "shared_access"}, (0, REFUSED)),
        (_mine(visibility="system"), BOB, {"reason": "owner_match"}, (0, REFUSED)),
        (_mine(), BOB, {"reason": "shared_access"}, (0, MISSING)),
        (_ownerless(), ALICE, {}, (1, None)),
        (_ownerless(), ADMIN, {"reason": "admin"}, (1, None)),
        (_ownerless(visibility="system"), BOB, {"reason": "shared_access"}, (0, REFUSED)),
        (_ownerless(), BOB, {"reason": "shared_access"}, (0, MISSING)),
        (_ownerless(visibility="system", source_session_id="session-2"), ALICE, {}, (0, REFUSED)),
        (_ownerless(visibility="system"), BOB, {"chat_id": "session-2"}, (0, REFUSED)),
    ],
    ids=[
        "the-entry-owner",
        "an-administrator",
        "a-person-the-chat-is-shared-with",
        "the-chat-owner-and-another-person-s-entry",
        "an-entry-that-cannot-be-read-answers-as-missing",
        "the-chat-owner-and-an-ownerless-entry-of-the-chat",
        "an-administrator-and-an-ownerless-entry",
        "a-shared-person-and-an-ownerless-entry",
        "a-shared-person-and-an-unreadable-ownerless-entry",
        "an-ownerless-entry-of-another-chat",
        "a-check-that-was-about-another-chat",
    ],
)
async def test_a_mark_follows_the_permission_of_the_entry(metadata, user, request_, expected):
    """#24251: ``can_write_fact`` decides, and the chat's owner may also mark the chat's ownerless entries."""
    assert await _unmark(metadata, user, **request_) == expected


@pytest.mark.asyncio
async def test_what_a_chat_stores_can_be_marked_by_the_chat_s_owner():
    """The metadata is built by the manager that files the facts, so the rule fits what is really stored."""
    from api.chat_knowledge_manager import ChatKnowledgeManager

    for filed_for in ("alice", None):  # the recorded owner, and a context that has none
        context = SimpleNamespace(user_id=filed_for)
        metadata = ChatKnowledgeManager._build_chat_kb_metadata(None, {"title": "t"}, SESSION, context)
        assert metadata.get("owner_id") == filed_for
        assert await _unmark(metadata, ALICE) == (1, None)


@pytest.mark.asyncio
async def test_a_gate_that_cannot_answer_is_an_error_and_marks_nothing(delete_route_gate):
    """#24251: "could not tell" is not "may not", and it is never "may"."""
    delete_route_gate.side_effect = HTTPException(status_code=500, detail="down")
    kb = _KB({"f1": _ownerless()})
    body = MarkFactsPreservedRequest(fact_ids=["f1"], preserve=False)

    with pytest.raises(HTTPException) as refused:
        await preserve_session_facts(SESSION, _request(kb, reason="shared_access"), body, BOB)

    assert refused.value.status_code == 500
    kb.update_fact.assert_not_awaited()
