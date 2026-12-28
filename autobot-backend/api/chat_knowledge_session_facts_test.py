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


def _request(kb):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(knowledge_base=kb)))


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
