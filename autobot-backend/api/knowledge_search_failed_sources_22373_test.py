# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A source of the multi-source search that fails is named, and is never read as "nothing found" (#22373).

The real routes and the real ``DocumentationSearcher``; only the stores and the embedder are faked.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import knowledge_search_aggregator as aggregator
from api import knowledge_search_documentation as documentation
from api.schemas_knowledge import ContextRequest, SearchRequest
from autobot_shared.embedding_model import SearchFailedError
from autobot_shared.partial_search import DEGRADED_KEY, PARTIAL_SEARCH_NOTE
from knowledge.ownership import KnowledgeOwnership
from services.knowledge.doc_searcher import DocumentationSearcher

_USER = {"user_id": "u1", "role": "user"}
_REQ = SimpleNamespace(app=None)
_FACT = {"id": "f1", "content": "the redis worker", "score": 0.9, "metadata": {"visibility": "system"}}


@pytest.fixture(autouse=True)
def _documentation_is_down():
    """An initialized searcher whose embedder does not answer."""
    searcher = DocumentationSearcher()
    searcher._initialized = True
    searcher._embed_model = MagicMock(get_text_embedding=MagicMock(side_effect=ConnectionError("down")))
    with (
        patch.object(aggregator, "get_documentation_searcher", return_value=searcher),
        patch.object(documentation, "get_documentation_searcher", return_value=searcher),
    ):
        yield


def _knowledge_base(*facts: dict):
    kb = SimpleNamespace(
        search=AsyncMock(return_value={"results": [dict(fact) for fact in facts]}),
        get_fact_relations=AsyncMock(side_effect=ConnectionError("down")),
        ownership_manager=KnowledgeOwnership(None),
    )
    return patch.object(aggregator, "get_or_create_knowledge_base", AsyncMock(return_value=kb))


@pytest.mark.asyncio
async def test_a_failed_documentation_only_search_fails():
    body = SearchRequest(query="redis", include_sources=["documentation"])

    with _knowledge_base(), pytest.raises(SearchFailedError):
        await aggregator.search(_REQ, body, current_user=_USER)


@pytest.mark.asyncio
async def test_failed_relations_and_documentation_are_named_beside_the_facts():
    body = SearchRequest(query="redis", include_sources=["facts", "relations", "documentation"])

    with _knowledge_base(_FACT):
        answer = await aggregator.search(_REQ, body, current_user=_USER)

    assert answer["sources_failed"] == ["relations", "documentation"]
    assert [fact[DEGRADED_KEY] for fact in answer["facts"]] == [True]


@pytest.mark.asyncio
async def test_the_model_context_says_that_the_documentation_failed():
    body = ContextRequest(query="how do I restart redis", include_relations=False)

    with _knowledge_base(_FACT):
        answer = await aggregator.get_llm_context(_REQ, body, current_user=_USER)
    assert answer["context"].startswith(PARTIAL_SEARCH_NOTE) and len(answer["citations"]) == 1

    with _knowledge_base(), pytest.raises(SearchFailedError):
        await aggregator.get_llm_context(_REQ, body, current_user=_USER)


@pytest.mark.asyncio
async def test_the_documentation_route_lets_the_failure_through():
    with pytest.raises(SearchFailedError):
        await documentation.search_documentation("redis")
