# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24392: a start address that changed after a run was cut off is not skipped on an old mark."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis

from knowledge.connectors.models import ConnectorConfig, ContentResult
from knowledge.connectors.web_crawler import WebCrawlerConnector
from web_fetch import FetchResult

_A, _B = "https://a.example.com", "https://b.example.com"


@pytest.fixture(autouse=True)
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    return fake


def _crawler(site: dict, stored: list, cut_off: str = "", broken: str = "") -> WebCrawlerConnector:
    """A crawler over *site* (address to text) that notes in *stored* every text it stores."""

    async def _pages(seed, *_) -> list[FetchResult]:
        if seed == cut_off:
            raise asyncio.CancelledError()
        return [FetchResult(url=seed, success=True, markdown=site[seed])]

    async def _keep(content: ContentResult) -> str:
        if content.content == broken:
            raise RuntimeError("store down")
        stored.append(content.content)
        return "success"

    config = ConnectorConfig(
        connector_id="wc", connector_type="web_crawler", name="wc", config={"urls": [_A, _B], "respect_robots": False}
    )
    connector = WebCrawlerConnector(config)
    connector._crawl_seed = AsyncMock(side_effect=_pages)
    connector._ingest_content = _keep
    return connector


async def _cut_off_after_a(site: dict) -> None:
    with pytest.raises(asyncio.CancelledError):
        await _crawler(site, [], cut_off=_B).sync()


def _later(monkeypatch, seconds: int) -> None:
    now = time.time() + seconds
    monkeypatch.setattr("time.time", lambda: now)


async def test_a_changed_start_address_is_read_again_when_the_mark_is_old(monkeypatch) -> None:
    site, stored = {_A: "first", _B: "other"}, []
    await _cut_off_after_a(site)
    site[_A] = "changed"
    _later(monkeypatch, 3 * 3600)  # past the two hours a mark without a version counts, inside the checkpoint's day

    assert (await _crawler(site, stored).sync()).status == "success"

    assert stored == ["changed", "other"]


async def test_a_run_that_resumes_soon_does_not_start_from_zero(monkeypatch) -> None:
    site, stored = {_A: "first", _B: "other"}, []
    await _cut_off_after_a(site)
    _later(monkeypatch, 60)

    result = await _crawler(site, stored).sync()

    assert (result.status, result.resumed_from_checkpoint, stored) == ("success", True, ["other"])


async def test_a_run_that_ended_with_an_error_is_not_resumed() -> None:
    site, stored = {_A: "first", _B: "other"}, []
    assert (await _crawler(site, [], broken="other").sync()).status == "partial"
    site[_A] = "changed"

    assert (await _crawler(site, stored).sync()).status == "success"

    assert stored == ["changed", "other"]


async def test_a_mark_without_a_time_does_not_count() -> None:
    """As written before #24392: how old it is cannot be told."""
    connector = _crawler({}, [])
    await connector._write_checkpoint("versioned", "v1")
    from autobot_shared.redis_client import get_async_redis_client

    await (await get_async_redis_client()).hset(connector._checkpoint_key(), "undated", "")

    assert await connector._read_checkpoint() == {"versioned": "v1"}
