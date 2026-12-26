# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A run JWT is the model calling: it never reads or writes with its user's admin role (#16665).

The same admin signed in directly keeps the audited read-all on search, vector similarity and reads by id.
Summarize and QA are grounding passes and stay scoped for both.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import knowledge_mcp
from knowledge.write_scope import guard_caller_metadata
from services.run_jwt import run_jwt_principal
from testkit.read_path_fakes_16665 import PRIVATE_B, SHARED, FakeKB, text_of

ADMIN = {"user_id": "alice", "role": "admin", "auth_method": "jwt"}
MODEL = run_jwt_principal({"run_id": "r1", "user_id": "alice", "user_role": "admin"})

READS = {
    "search": lambda user: knowledge_mcp.mcp_search_knowledge_base(
        knowledge_mcp.KnowledgeSearchRequest(query="q"), user
    ),
    "vector": lambda user: knowledge_mcp.mcp_vector_similarity_search({"query": "q", "threshold": 0.1}, user),
    "doc": lambda user: knowledge_mcp.read_kb_resource({"uri": "kb://doc/f-b"}, user),
    "chunk": lambda user: knowledge_mcp.read_kb_resource({"uri": "kb://chunk/f-b"}, user),
}
GROUNDING = {
    "summarize": lambda user: knowledge_mcp.mcp_summarize_knowledge_topic({"topic": "t"}, user),
    "qa": lambda user: knowledge_mcp.mcp_langchain_qa_chain({"question": "q", "context_size": 5}, user),
}


@pytest.fixture
def audit():
    with patch("knowledge.search_filters.audit_admin_read", AsyncMock(return_value=True)) as audited:
        yield audited


async def _call(route, user: dict, kb) -> dict:
    with (
        patch.object(knowledge_mcp, "get_knowledge_base_async", return_value=kb),
        patch.object(knowledge_mcp, "_get_chat_ollama", return_value=None),
    ):
        return await route(user)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [*READS.values(), *GROUNDING.values()], ids=[*READS, *GROUNDING])
async def test_an_admins_run_jwt_does_not_see_another_users_private_fact(audit, route) -> None:
    response = await _call(route, MODEL, FakeKB())

    assert PRIVATE_B not in text_of(response)
    audit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", list(READS.values()), ids=list(READS))
async def test_the_same_admin_signed_in_directly_sees_it_and_is_audited(audit, route) -> None:
    response = await _call(route, ADMIN, FakeKB())

    assert PRIVATE_B in text_of(response)
    audit.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [None, "development", "device_jwt", "something-new"])
async def test_an_admin_without_a_verified_sign_in_is_treated_as_a_model_call(audit, method) -> None:
    caller = {"user_id": "alice", "role": "admin", **({"auth_method": method} if method else {})}

    response = await _call(READS["search"], caller, FakeKB())

    assert PRIVATE_B not in text_of(response)
    audit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["session", "jwt_websocket"])
async def test_the_other_verified_sign_ins_keep_the_admin_read(audit, method) -> None:
    response = await _call(READS["search"], {**ADMIN, "auth_method": method}, FakeKB())

    assert PRIVATE_B in text_of(response)


async def _add(metadata: dict, user: dict):
    """The metadata the knowledge base would store, seen under the write scope the route opens."""
    stored: list = []

    async def _store(**document):
        stored.append(guard_caller_metadata(document["metadata"]))
        return {"status": "success", "fact_id": "d1"}

    kb = SimpleNamespace(add_document=_store)
    request = SimpleNamespace(content="c", metadata=metadata, source="mcp")
    await _call(lambda caller: knowledge_mcp.mcp_add_to_knowledge_base(request, caller), user, kb)
    return stored


@pytest.mark.asyncio
async def test_a_model_call_cannot_make_an_admins_fact_platform_wide() -> None:
    with pytest.raises(HTTPException) as refused:
        await _add({"visibility": "system"}, MODEL)
    assert refused.value.status_code == 403


@pytest.mark.asyncio
async def test_a_model_call_stamps_the_chat_user_as_owner_whatever_it_sends() -> None:
    assert await _add({"title": "t", "owner_id": "bob"}, MODEL) == [
        {"title": "t", "owner_id": "alice", "source": "mcp"}
    ]


@pytest.mark.asyncio
async def test_the_admin_signed_in_directly_still_chooses_the_owner() -> None:
    [stored] = await _add({"owner_id": "bob", "visibility": "system"}, ADMIN)
    assert (stored["owner_id"], stored["visibility"]) == ("bob", "system")


def _unsearchable() -> FakeKB:
    kb = FakeKB()
    kb.vector_store = None
    kb.search = AsyncMock(return_value=[])
    return kb


def _raising() -> FakeKB:
    kb = FakeKB()
    kb.search = AsyncMock(side_effect=RuntimeError("search failed"))  # #22373's SearchFailedError is one
    return kb


SEARCHES = {name: {**READS, **GROUNDING}[name] for name in ("search", "vector", "summarize", "qa")}


@pytest.mark.asyncio
@pytest.mark.parametrize("make_kb", [_unsearchable, _raising], ids=["no-vector-store", "raises"])
@pytest.mark.parametrize("route", list(SEARCHES.values()), ids=list(SEARCHES))
async def test_a_search_that_could_not_run_is_not_reported_as_nothing_found(audit, route, make_kb) -> None:
    assert (await _call(route, ADMIN, make_kb()))["success"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route",
    [
        lambda user: knowledge_mcp.mcp_get_knowledge_stats(knowledge_mcp.KnowledgeStatsRequest(), user),
        lambda user: knowledge_mcp.read_kb_resource({"uri": "kb://stats"}, user),
        lambda user: knowledge_mcp.list_kb_resources(user),
    ],
    ids=["tool", "resource", "listing"],
)
async def test_degraded_statistics_are_not_reported_as_zero(route) -> None:
    kb = FakeKB()
    kb.redis_index_name = "idx"
    kb.get_stats = AsyncMock(return_value={"status": "error", "total_documents": 0})

    assert (await _call(route, ADMIN, kb))["success"] is False


@pytest.mark.asyncio
async def test_a_subscription_says_that_no_notification_will_arrive() -> None:
    manager = SimpleNamespace(subscribe=AsyncMock(return_value=True))
    request = SimpleNamespace(uri=f"kb://doc/{SHARED[:4]}", session_id="session-1")
    with patch("services.mcp_subscription_manager.get_mcp_subscription_manager", return_value=manager):
        response = await knowledge_mcp.subscribe_kb_resource(request, ADMIN)

    assert response["notifications"] is False
    assert "no notification will arrive" in response["message"]
