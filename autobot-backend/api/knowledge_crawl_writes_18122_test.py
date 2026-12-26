# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A crawl asked for by a person or their agent stores in their write scope; the REST route gates ingest (#18122)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import knowledge_crawl
from api.schemas_knowledge_web import CrawlRequest
from chat_workflow.tool_handler import ToolHandlerMixin
from knowledge.connectors.web_crawler import WebCrawlerConnector
from llm_shared.run_credentials import llm_principal_scope
from tests.helpers._storing_kb import StoringFakeKB
from tools.tool_registry import ToolRegistry
from web_fetch.types import FetchResult

URL = "https://example.test/page"
PAGE = FetchResult(url=URL, success=True, markdown="# page", title="page", source="bs4")
ADMIN = {"user_id": "alice", "role": "admin", "auth_method": "jwt"}


async def _agent_tool(surface: str) -> str:
    params = {"seed_urls": [URL], "ingest": True, "respect_robots": False}
    if surface == "chat":
        return await ToolHandlerMixin._exec_crawl_site(SimpleNamespace(), params)
    return (await ToolRegistry.crawl_site(SimpleNamespace(), **params))["result"]


@pytest.fixture
def kb():
    with (
        StoringFakeKB().rows_patched() as ready,
        patch("knowledge.get_knowledge_base", AsyncMock(return_value=ready)),
        patch.object(WebCrawlerConnector, "_crawl_seed", AsyncMock(return_value=[PAGE])),
    ):
        yield ready


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["chat", "registry"])
async def test_an_agents_crawl_stores_the_turns_users_private_page(kb, surface: str) -> None:
    with llm_principal_scope("alice"):
        answer = await _agent_tool(surface)

    [row] = kb.rows.values()
    assert row["metadata"]["owner_id"] == "alice" and row["metadata"].get("visibility", "private") == "private"
    assert "1 stored" in answer


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["chat", "registry"])
async def test_an_agents_crawl_with_no_user_stores_nothing_and_says_so(kb, surface: str) -> None:
    answer = await _agent_tool(surface)

    assert kb.rows == {} and "1 not stored" in answer


@pytest.mark.asyncio
async def test_the_rest_route_stores_the_admins_private_page(kb) -> None:
    request = CrawlRequest(seeds=[URL], ingest=True, respect_robots=False)
    with patch.object(knowledge_crawl, "check_admin_permission", AsyncMock(return_value=True)):
        response = await knowledge_crawl.crawl_url_endpoint(request, current_user=ADMIN)

    [row] = kb.rows.values()
    assert response.indexed and row["metadata"]["owner_id"] == "alice"
    assert row["metadata"]["visibility"] == "private"


@pytest.mark.asyncio
async def test_the_rest_route_refuses_ingest_without_the_add_permission_and_still_crawls(kb) -> None:
    user = {"user_id": "bob", "role": "user", "auth_method": "jwt"}
    gate = AsyncMock(side_effect=HTTPException(status_code=403))
    with patch.object(knowledge_crawl, "check_admin_permission", gate):
        with pytest.raises(HTTPException) as refused:
            await knowledge_crawl.crawl_url_endpoint(
                CrawlRequest(seeds=[URL], ingest=True, respect_robots=False), current_user=user
            )
        plain = await knowledge_crawl.crawl_url_endpoint(
            CrawlRequest(seeds=[URL], ingest=False, respect_robots=False), current_user=user
        )

    assert refused.value.status_code == 403 and kb.rows == {}
    assert plain.count == 1 and plain.indexed is False
