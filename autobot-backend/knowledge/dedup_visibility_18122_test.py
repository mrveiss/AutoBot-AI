# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An existing fact answers a write only if that writer may read it; a system write only a shared one (#18122).

Every case goes through the real ``store_fact`` and its duplicate check.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.chat_knowledge import create_chat_context
from api.chat_knowledge_manager import ChatKnowledgeManager
from api.schemas_knowledge import CreateContextRequest
from knowledge.write_scope import caller_write_scope
from tests.helpers._storing_kb import StoringFakeKB

TEXT = "The relay restarts every night at three."
SHARED = {"visibility": "system"}


async def _store(kb, user: str | None, metadata: dict | None = None, role: str = "user") -> dict:
    """One write of ``TEXT``: by *user*, or a system write when there is none."""
    if user is None:
        return await kb.store_fact(TEXT, dict(metadata or {}))
    with caller_write_scope(user, None, role):
        return await kb.store_fact(TEXT, dict(metadata or {}))


@pytest.fixture
def kb():
    with StoringFakeKB().rows_patched() as ready:
        yield ready


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{}, {"unique_key": "relay"}], ids=["content-hash", "unique-key"])
@pytest.mark.parametrize("role", ["user", "admin"])
async def test_another_persons_private_fact_stops_no_one_and_is_never_named(kb, extra, role) -> None:
    alice = await _store(kb, "alice", extra)
    bob = await _store(kb, "bob", extra, role)

    assert (alice["status"], bob["status"]) == ("success", "success")
    assert bob["fact_id"] != alice["fact_id"]
    assert len(kb.rows) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{}, {"unique_key": "relay"}], ids=["content-hash", "unique-key"])
async def test_each_writer_is_answered_with_their_own_copy_whatever_the_index_holds(kb, extra) -> None:
    alice = await _store(kb, "alice", extra)
    bob = await _store(kb, "bob", extra)  # the one-id index now names Bob's

    again = [await _store(kb, who, extra) for who in ("alice", "bob")]

    assert [(r["status"], r["fact_id"]) for r in again] == [
        ("duplicate", alice["fact_id"]),
        ("duplicate", bob["fact_id"]),
    ]


@pytest.mark.asyncio
async def test_a_system_write_is_not_answered_by_a_private_fact(kb) -> None:
    mine = await _store(kb, "alice")
    synced = await _store(kb, None, SHARED)

    assert synced["status"] == "success" and synced["fact_id"] != mine["fact_id"]


@pytest.mark.asyncio
async def test_an_owner_named_in_unscoped_metadata_does_not_make_the_write_theirs(kb) -> None:
    """#18122: that field can be request text, so it must not reveal the named person's private fact."""
    alice = await _store(kb, "alice")

    claimed = await _store(kb, None, {"owner_id": "alice"})

    assert claimed["status"] == "success" and claimed["fact_id"] != alice["fact_id"]


@pytest.mark.asyncio
async def test_a_shared_fact_answers_everyone(kb) -> None:
    synced = await _store(kb, None, SHARED)

    answers = [await _store(kb, None, SHARED), await _store(kb, "bob")]

    assert [(r["status"], r["fact_id"]) for r in answers] == [("duplicate", synced["fact_id"])] * 2


@pytest.mark.asyncio
async def test_a_system_write_nobody_would_see_is_answered_by_its_unowned_twin(kb) -> None:
    first = await _store(kb, None)

    assert (await _store(kb, None))["fact_id"] == first["fact_id"]
    assert (await _store(kb, None, SHARED))["status"] == "success", "a shared write needs a shared answer"


def _near(fact_id: str) -> MagicMock:
    """A vector store whose closest hit is *fact_id* at distance 0."""
    hit = {"ids": [[fact_id]], "distances": [[0.0]], "metadatas": [[{"fact_id": fact_id}]]}
    return MagicMock(_collection=MagicMock(query=MagicMock(return_value=hit)))


@pytest.mark.asyncio
async def test_a_near_duplicate_answers_only_its_reader(kb) -> None:
    alice = await _store(kb, "alice")
    kb.vector_store = _near(alice["fact_id"])
    reworded = "The relay restarts each night at three."
    space = MagicMock(model="m", vector_store=kb.vector_store)

    with (
        patch("knowledge.facts.current_space", AsyncMock(return_value=space)),
        patch("knowledge.facts.embed_in_windows", AsyncMock(return_value=[0.1])),
    ):
        with caller_write_scope("bob", None, "user"):
            bob = await kb.store_fact(reworded, {}, near_match=True)
        with caller_write_scope("alice", None, "user"):
            again = await kb.store_fact(reworded + " Always.", {}, near_match=True)

    assert bob["status"] == "success"
    assert (again["status"], again["fact_id"]) == ("duplicate", alice["fact_id"])


@pytest.mark.asyncio
async def test_a_context_belongs_to_the_signed_in_user_whatever_the_body_says():
    """#18122: facts compiled from this context take its owner, so a body must not be able to name one."""
    manager = object.__new__(ChatKnowledgeManager)
    manager.chat_contexts = {}
    body = CreateContextRequest.model_validate({"chat_id": "c1", "user_id": "bob"})

    with (
        patch("api.chat_knowledge.get_chat_knowledge_manager_instance", AsyncMock(return_value=manager)),
        # "c1" is a new chat: nothing stored, no recorded owner.
        patch("api.chat_knowledge_access.read_owner", AsyncMock(return_value=None)),
        patch("api.chat_knowledge_access.get_chat_history_manager", MagicMock()),
        patch("api.chat_knowledge_access.session_file_exists", AsyncMock(return_value=False)),
    ):
        await create_chat_context(body, None, {"user_id": "alice", "role": "user", "auth_method": "jwt"})

    compiled = manager._build_chat_kb_metadata({}, "c1", manager.chat_contexts["c1"])
    assert compiled["owner_id"] == "alice"


@pytest.mark.asyncio
async def test_an_admins_repeat_of_their_own_add_stores_one_fact(kb) -> None:
    first = await _store(kb, "root", role="admin")
    again = await _store(kb, "root", role="admin")
    bob = await _store(kb, "bob")

    assert again["status"] == "duplicate" and again["fact_id"] == first["fact_id"]
    assert bob["status"] == "success" and bob["fact_id"] != first["fact_id"]


@pytest.mark.asyncio
async def test_a_repeated_compile_for_one_owner_stores_one_fact(kb) -> None:
    """#18122: the owner and visibility a chat compile writes; a different reach is not answered."""
    mine = {"owner_id": "alice", "visibility": "private"}
    first = await _store(kb, None, mine)

    again = await _store(kb, None, mine)
    other = await _store(kb, None, {"owner_id": "carol", "visibility": "private"})

    assert again["status"] == "duplicate" and again["fact_id"] == first["fact_id"]
    assert other["status"] == "success" and other["fact_id"] != first["fact_id"]
