# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""POST /advanced_search filters results by the caller's access (#16665).

Uses a real KnowledgeOwnership.check_access rather than mocking it away, so
this proves the route's own filtering wiring, not just that a mock was called.

Issue #16654/#16745: an admin caller gets no bypass either -- confirmed by
the admin-role negative control below.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from advanced_rag_optimizer import RAGMetrics, RankedResult
from api.knowledge_rag import advanced_search
from knowledge.ownership import KnowledgeOwnership
from knowledge.schemas.rag import AdvancedSearchRequest


def _result(fact_id: str, owner_id: str, visibility: str = "private") -> RankedResult:
    return RankedResult(
        content=fact_id,
        metadata={"id": fact_id, "owner_id": owner_id, "visibility": visibility},
        semantic_score=0.9,
        keyword_score=0.5,
        hybrid_score=0.8,
        relevance_rank=1,
        source_path="kb",
    )


def _make_rag_service(results: list) -> MagicMock:
    rag_service = MagicMock()
    rag_service.kb_adapter.kb.ownership_manager = KnowledgeOwnership(redis_client=object())
    rag_service.advanced_search = AsyncMock(return_value=(results, RAGMetrics()))
    return rag_service


def _current_user(user_id: str, role: str = "user") -> dict:
    return {"user_id": user_id, "role": role}


@pytest.mark.asyncio
async def test_advanced_search_hides_another_users_private_fact():
    mine = _result("f1", owner_id="u1")
    others_private = _result("f2", owner_id="u99")
    rag_service = _make_rag_service([mine, others_private])

    result = await advanced_search(
        request=AdvancedSearchRequest(query="test"),
        rag_service=rag_service,
        current_user=_current_user("u1"),
    )

    ids = {r["metadata"]["id"] for r in result["results"]}
    assert ids == {"f1"}, f"user u1 must not see u99's private fact: {result['results']}"
    assert result["total_results"] == 1


@pytest.mark.asyncio
async def test_advanced_search_returns_the_owners_own_private_fact():
    rag_service = _make_rag_service([_result("f1", owner_id="u1")])

    result = await advanced_search(
        request=AdvancedSearchRequest(query="test"),
        rag_service=rag_service,
        current_user=_current_user("u1"),
    )

    assert [r["metadata"]["id"] for r in result["results"]] == ["f1"]


@pytest.mark.asyncio
async def test_advanced_search_gives_an_admin_no_bypass_of_another_users_private_fact():
    """Negative control for #16716/#16665/#16654/#16745: an ADMIN caller must not see another
    user's private fact either. Exercises the real ``filter_search_results_by_permission`` ->
    ``KnowledgeOwnership.check_access`` call -- fails if the ``is_admin=`` bypass were restored.
    """
    others_private = _result("f2", owner_id="u99")
    rag_service = _make_rag_service([others_private])

    result = await advanced_search(
        request=AdvancedSearchRequest(query="test"),
        rag_service=rag_service,
        current_user=_current_user("u2", role="admin"),
    )

    ids = {r["metadata"]["id"] for r in result["results"]}
    assert ids == set(), f"admin u2 must not see u99's private fact (#16654/#16745): {result['results']}"


@pytest.mark.asyncio
async def test_advanced_search_hands_the_service_the_callers_principal():
    """#16664: the service filters every leg for the principal the route builds from the caller."""
    rag_service = _make_rag_service([])

    await advanced_search(
        request=AdvancedSearchRequest(query="test"),
        rag_service=rag_service,
        current_user={"user_id": "u1", "org_id": "o1", "role": "admin"},
    )

    principal = rag_service.advanced_search.await_args.kwargs["principal"]
    assert (principal.user_id, principal.company_id, principal.is_authenticated) == ("u1", "o1", True)
