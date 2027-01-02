# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24390: the blocks nested in a Notion page are read, in the order of the page, or no text is given at all."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis

from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.notion import NotionConnector


@pytest.fixture(autouse=True)
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    return fake


def _block(text: str, block_id: str = "", kind: str = "paragraph") -> dict:
    block = {"type": kind, kind: {"rich_text": [{"plain_text": text}]}, "has_children": bool(block_id)}
    return {**block, "id": block_id} if block_id else block


def _connector(children: dict, refused: str = "") -> NotionConnector:
    """A page ``p1`` whose blocks, by the id they are under, are *children*; *refused* cannot be read."""
    connector = NotionConnector(ConnectorConfig(connector_id="c1", connector_type="notion", name="n", config={}))

    async def _request(_method: str, endpoint: str, json_data=None) -> dict:
        if endpoint.startswith("/pages/"):
            return {"status_code": 200, "body": {"last_edited_time": "v1", "properties": {}}}
        under = endpoint.split("/")[2]
        if under == refused:
            return {"status_code": 403, "body": {}}
        return {"status_code": 200, "body": {"results": children[under], "has_more": False}}

    connector._notion_request = _request
    return connector


_PAGE = {
    "p1": [_block("intro"), _block("toggle", "t1", "toggle"), _block("end")],
    "t1": [_block("inside", "t2", "bulleted_list_item"), _block("after inside")],
    "t2": [_block("deepest")],
}


async def test_nested_blocks_are_read_in_the_order_of_the_page() -> None:
    content = await _connector(_PAGE).fetch_content("p1")

    assert content.content == "intro\ntoggle\ninside\ndeepest\nafter inside\nend"


@pytest.mark.parametrize(
    "limit, text",
    [(1, "intro\ntoggle\nend"), (2, "intro\ntoggle\ninside\nafter inside\nend")],
)
async def test_blocks_below_the_depth_limit_are_left_out(monkeypatch, limit, text) -> None:
    monkeypatch.setattr("knowledge.connectors.notion.NOTION_BLOCK_DEPTH", limit)

    content = await _connector(_PAGE).fetch_content("p1")

    assert content.content == text
    assert len(content.unread) == 1 and "depth limit" in content.unread[0]


def _synced(monkeypatch, status: int | None) -> tuple[NotionConnector, AsyncMock]:
    """The connector of one database with the page ``p1``; block ``t2`` answers *status*, None: it times out."""
    store = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr("knowledge.get_knowledge_base", AsyncMock(return_value=AsyncMock(store_fact=store)))
    connector = _connector(_PAGE)
    connector._database_ids, connector.backoff_time = ["d"], lambda _attempt: 0
    read = connector._notion_request

    async def _request(method: str, endpoint: str, json_data=None) -> dict:
        if endpoint.startswith("/databases/"):
            return {"status_code": 200, "body": {"results": [{"id": "p1", "last_edited_time": "v1"}]}}
        if endpoint.startswith("/blocks/t2/"):
            if status is None:
                raise TimeoutError
            return {"status_code": status, "body": {}}
        return await read(method, endpoint, json_data)

    connector._notion_request = _request
    return connector, store


@pytest.mark.parametrize("status", [403, 404])
async def test_a_nested_level_that_is_closed_is_named_and_the_rest_is_stored(monkeypatch, status) -> None:
    connector, store = _synced(monkeypatch, status)

    result = await connector.sync()

    assert (result.status, result.errors, result.added) == ("success", [], 1)
    assert store.await_args.args[0] == "intro\ntoggle\ninside\nafter inside\nend"
    assert result.warnings == ["source_id=p1: not read: part of what is under Notion block t2 (HTTP %d)" % status]


@pytest.mark.parametrize("status", [429, 500, 0, None], ids=["rate-limit", "server-error", "no-answer", "timeout"])
async def test_a_nested_level_that_fails_for_now_stores_nothing(monkeypatch, status) -> None:
    """What is stored stays: a shorter copy never replaces it."""
    connector, store = _synced(monkeypatch, status)

    result = await connector.sync()

    assert (result.status, result.added, result.sources_failed, result.warnings) == ("partial", 0, 1, [])
    store.assert_not_awaited()


async def test_a_page_whose_own_blocks_are_closed_gives_no_text() -> None:
    assert await _connector(_PAGE, "p1").fetch_content("p1") is None


async def test_a_sub_page_is_not_read_as_part_of_the_page() -> None:
    page = {"p1": [_block("intro"), {"type": "child_page", "child_page": {}, "has_children": True, "id": "s1"}]}

    assert (await _connector(page).fetch_content("p1")).content == "intro"


async def test_the_rows_of_a_table_are_read() -> None:
    row = {"type": "table_row", "table_row": {"cells": [[{"plain_text": "a"}], [{"plain_text": "b"}]]}}
    page = {"p1": [{"type": "table", "table": {}, "has_children": True, "id": "tb"}], "tb": [row]}

    assert (await _connector(page).fetch_content("p1")).content == "a | b"
