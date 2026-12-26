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
from tests.helpers._storing_kb import StoringFakeKB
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


async def _crawl_into(kb, user: dict) -> dict:
    """The route's answer to *user* crawling ``URL`` with ingest into *kb*."""
    request = {"seed_urls": [URL], "ingest": True, "respect_robots": False}
    with (
        patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(WebCrawlerConnector, "_crawl_seed", AsyncMock(return_value=[PAGE])),
    ):
        return await knowledge_mcp.mcp_crawl_site(request, current_user=user)


async def _crawl(user: dict) -> tuple:
    stored: list = []
    assert (await _crawl_into(_kb(stored), user))["success"] is True
    [written] = stored
    return written


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [ADMIN, MODEL, BOB], ids=["admin", "model-for-admin", "user"])
async def test_a_crawled_page_is_the_callers_and_private(user: dict) -> None:
    fact_id, metadata = await _crawl(user)

    assert (metadata["owner_id"], metadata.get("visibility", "private")) == (user["user_id"], "private")
    assert fact_id != _url_to_source_id(URL), "the URL's own id is the sync's: a crawl must not overwrite it"


@pytest.mark.asyncio
async def test_a_second_callers_crawl_of_a_page_is_stored_and_a_repeat_is_counted_as_already_there() -> None:
    """Through the real ``store_fact`` and its duplicate check (#18122)."""
    with StoringFakeKB().rows_patched() as kb:
        answers = [await _crawl_into(kb, user) for user in (ADMIN, BOB, BOB)]

    assert [(a["stored"], a["duplicate"], a["failed"]) for a in answers] == [(1, 0, 0), (1, 0, 0), (0, 1, 0)]
    assert sorted(row["metadata"]["owner_id"] for row in kb.rows.values()) == ["alice", "bob"]
    assert {row["metadata"]["source_type"] for row in kb.rows.values()} == {"connector"}


@pytest.mark.asyncio
async def test_a_crawl_that_stored_nothing_does_not_report_success() -> None:
    kb = SimpleNamespace(store_fact=AsyncMock(return_value={"status": "error", "message": "no"}))

    answer = await _crawl_into(kb, BOB)

    assert (answer["success"], answer["stored"], answer["failed"]) == (False, 0, 1)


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
