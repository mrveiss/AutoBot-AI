# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The MCP add route answers from ``add_document``'s result dict, not with the dict as the id (#18122)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import knowledge_mcp
from knowledge.schemas.mcp import McpAddDocumentResponse

_MULTI = {"fact_id": "d1", "document_id": "d1", "chunks_stored": 2, "chunks_total": 3}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "success", "document_id"),
    [
        ({"status": "success", "fact_id": "d1", "action": "created"}, True, "d1"),
        ({**_MULTI, "status": "success", "chunks_stored": 3}, True, "d1"),
        ({**_MULTI, "status": "partial"}, True, "d1"),
        ({"status": "duplicate", "fact_id": "someone-elses"}, False, None),
        ({"status": "timeout", "message": "Document addition timed out"}, False, None),
        ({"status": "error", "message": "Document operation failed"}, False, None),
    ],
    ids=["one-chunk", "chunked", "partial", "duplicate", "timeout", "error"],
)
async def test_the_add_route_maps_the_result_status(result, success, document_id):
    kb = MagicMock()
    kb.add_document = AsyncMock(return_value=result)
    request = SimpleNamespace(content="c", metadata={}, source="mcp")
    with patch.object(knowledge_mcp, "get_knowledge_base_async", AsyncMock(return_value=kb)):
        response = await knowledge_mcp.mcp_add_to_knowledge_base(request, current_user={"user_id": "u1"})

    answer = McpAddDocumentResponse.model_validate(response)  # the route's declared shape: a dict id was a 500
    assert (answer.success, answer.document_id) == (success, document_id)
