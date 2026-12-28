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

from api import knowledge_crawl, knowledge_extract, knowledge_scrape
from api.schemas_knowledge_web import CrawlRequest, ExtractPageRequest, ScrapeRequest
from chat_workflow.tool_handler import ToolHandlerMixin
from knowledge.connectors.web_crawler import WebCrawlerConnector
from llm_shared.run_credentials import llm_principal_scope
from tests.helpers._storing_kb import StoringFakeKB
from tools.tool_registry import ToolRegistry
from web_fetch.extractors import InspectedPage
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
    with patch.object(knowledge_crawl, "check_knowledge_write_permission", AsyncMock()):
        response = await knowledge_crawl.crawl_url_endpoint(request, current_user=ADMIN)

    [row] = kb.rows.values()
    assert response.indexed and row["metadata"]["owner_id"] == "alice"
    assert row["metadata"]["visibility"] == "private"


async def _scrape(ingest: bool, user: dict) -> AsyncMock:
    with (
        patch("api.knowledge_scrape.WebFetcher.fetch", AsyncMock(return_value=PAGE)),
        patch("web_fetch.ingest.ingest_markdown", AsyncMock(return_value=True)) as stored,
    ):
        await knowledge_scrape.scrape_url(ScrapeRequest(url=URL, ingest=ingest), current_user=user)
    return stored


async def _extract(ingest: bool, user: dict) -> AsyncMock:
    extracted = ({"url": URL, "data": {}, "schema_valid": True}, InspectedPage(url=URL, title="t", markdown="# p"))
    with (
        patch("api.knowledge_extract.extract_with_page", AsyncMock(return_value=extracted)),
        patch("api.knowledge_extract.ingest_markdown", AsyncMock(return_value=True)) as stored,
    ):
        request = ExtractPageRequest(url=URL, schema={"type": "object"}, ingest=ingest)
        await knowledge_extract.extract_url_endpoint(request, current_user=user)
    return stored


async def _crawl(ingest: bool, user: dict) -> AsyncMock:
    request = CrawlRequest(seeds=[URL], ingest=ingest, respect_robots=False)
    with patch.object(WebCrawlerConnector, "_ingest_content", AsyncMock(return_value="success")) as stored:
        await knowledge_crawl.crawl_url_endpoint(request, current_user=user)
    return stored


ROUTES = {"crawl": _crawl, "scrape": _scrape, "extract": _extract}


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(ROUTES))
async def test_ingest_needs_knowledge_write_and_the_page_alone_does_not(kb, route: str) -> None:
    reader = {"user_id": "bob", "role": "user", "auth_method": "jwt"}
    with pytest.raises(HTTPException) as refused:
        await ROUTES[route](True, reader)
    stored = await ROUTES[route](False, reader)

    assert refused.value.status_code == 403
    stored.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(ROUTES))
async def test_a_role_with_knowledge_write_may_ingest(kb, route: str) -> None:
    editor = {"user_id": "erin", "role": "editor", "auth_method": "jwt"}

    stored = await ROUTES[route](True, editor)

    stored.assert_awaited_once()
