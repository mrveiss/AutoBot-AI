# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A page ``crawl_site`` stores belongs to the caller and is private; a connector sync still shares it (#18122)."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from api import knowledge_mcp
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.web_crawler import WebCrawlerConnector, _fetch_result_to_content, _url_to_source_id
from knowledge.write_scope import guard_caller_metadata
from services.run_jwt import run_jwt_principal
from web_fetch.types import FetchResult

URL = "https://example.test/page"
PAGE = FetchResult(url=URL, success=True, markdown="# page", title="page", source="bs4")
ADMIN = {"user_id": "alice", "role": "admin", "auth_method": "jwt"}
MODEL = run_jwt_principal({"run_id": "r1", "user_id": "alice", "user_role": "admin"})
BOB = {"user_id": "bob", "role": "user", "auth_method": "jwt"}


def _kb(stored: list) -> SimpleNamespace:
    """A KB that records what its write guard would let through, under whatever scope is open."""

    async def store_fact(text, metadata, fact_id=None):
        stored.append((fact_id, guard_caller_metadata(metadata)))
        return {"status": "success", "fact_id": fact_id}

    return SimpleNamespace(store_fact=store_fact)


async def _crawl(user: dict) -> tuple:
    stored: list = []
    request = {"seed_urls": [URL], "ingest": True, "respect_robots": False}
    with (
        patch("knowledge.get_knowledge_base", AsyncMock(return_value=_kb(stored))),
        patch.object(WebCrawlerConnector, "_crawl_seed", AsyncMock(return_value=[PAGE])),
    ):
        assert (await knowledge_mcp.mcp_crawl_site(request, current_user=user))["success"] is True
    [written] = stored
    return written


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [ADMIN, MODEL, BOB], ids=["admin", "model-for-admin", "user"])
async def test_a_crawled_page_is_the_callers_and_private(user: dict) -> None:
    fact_id, metadata = await _crawl(user)

    assert (metadata["owner_id"], metadata.get("visibility", "private")) == (user["user_id"], "private")
    assert fact_id != _url_to_source_id(URL), "the URL's own id is the sync's: a crawl must not overwrite it"


@pytest.mark.asyncio
async def test_two_callers_crawling_one_page_get_two_facts() -> None:
    assert (await _crawl(ADMIN))[0] != (await _crawl(BOB))[0]


@pytest.mark.asyncio
async def test_a_connector_sync_still_stores_a_shared_document_under_the_url_id() -> None:
    """The contrast: no caller scope, so the same page is system work."""
    stored: list = []
    cfg = ConnectorConfig(connector_id="c1", connector_type="web_crawler", name="c1", config={"urls": [URL]})
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=_kb(stored))):
        await WebCrawlerConnector(cfg)._ingest_content(_fetch_result_to_content(PAGE, "c1"))

    [(fact_id, metadata)] = stored
    assert fact_id == hashlib.sha256(URL.encode("utf-8")).hexdigest()[:32]
    assert metadata["visibility"] == "system" and "owner_id" not in metadata
