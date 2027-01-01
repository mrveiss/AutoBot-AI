# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The legacy query route runs the canonical search as its caller (#16748)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import knowledge_search
from api.knowledge import query_knowledge
from api.schemas_knowledge import SearchRequest
from knowledge.schemas import QueryKnowledgeResponse

ADMIN = {"user_id": "a1", "role": "admin"}


@pytest.mark.asyncio
async def test_the_route_passes_the_request_and_the_caller_to_search():
    request, req = SearchRequest(query="q"), MagicMock()
    with patch.object(knowledge_search, "search", AsyncMock(return_value={"results": []})) as search:
        await query_knowledge(request=request, req=req, admin_check=True, current_user=ADMIN)

    search.assert_awaited_once_with(request, req, ADMIN)


@pytest.mark.parametrize(
    "answer",
    [
        {"results": [], "total_results": 0, "message": "not initialized"},
        knowledge_search._build_kb_not_initialized_response(),
        knowledge_search._build_search_response([], "q", "hybrid", "KnowledgeBase", message="empty"),
        {"status": "success", "synthesized_response": "a", "results": [{"id": "f1"}], "rag_applied": True},
        {"success": True, "results": [], "total_results": 0, "clusters": [{"topic": "t", "results": [{"id": "f1"}]}]},
    ],
    ids=["no-base", "not-initialized", "empty", "rag", "grouped"],
)
def test_every_answer_shape_of_search_fits_the_response_model(answer):
    assert QueryKnowledgeResponse.model_validate(answer).results == answer["results"]
