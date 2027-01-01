# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a run says about each source: a schema warning is no failure (#24294), a cancelled source is one (#24295)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis

from autobot_shared.eventually import eventually
from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.models import ChangeInfo, ConnectorConfig, ContentResult, SourceInfo


@pytest.fixture(autouse=True)
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    store = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr("knowledge.get_knowledge_base", AsyncMock(return_value=AsyncMock(store_fact=store)))
    return fake


class _Titled(AbstractConnector):
    """Declares a ``title`` for each source; ``untitled`` comes without one, ``raises`` fail with what they name."""

    connector_type = "outcomes-test"

    def __init__(self, names: str, concurrency: int = 1, raises: dict | None = None, untitled: str = "") -> None:
        config = ConnectorConfig(
            connector_id="c1", connector_type="t", name="t", config={}, max_concurrency=concurrency
        )
        super().__init__(config)
        self.names, self.raises, self.untitled, self.read = names, raises or {}, untitled, []

    @classmethod
    def output_schema(cls) -> dict:
        return {"type": "object", "required": ["title"], "properties": {"title": {"type": "string"}}}

    async def test_connection(self) -> bool:
        return True

    async def discover_sources(self) -> list[SourceInfo]:
        return []

    async def detect_changes(self, since=None) -> list[ChangeInfo]:
        now = datetime.now(timezone.utc)
        return [ChangeInfo(source_id=name, change_type="added", timestamp=now, version="v") for name in self.names]

    async def fetch_content(self, source_id: str) -> ContentResult:
        self.read.append(source_id)
        if source_id in self.raises:
            raise self.raises[source_id]
        metadata = {} if source_id in self.untitled else {"title": source_id}
        return ContentResult(source_id=source_id, content=source_id, content_type="text/plain", metadata=metadata)


async def test_a_stored_source_with_a_schema_warning_gets_its_checkpoint_beside_a_failed_one() -> None:
    connector = _Titled("ab", raises={"b": RuntimeError("source down")}, untitled="a")

    result = await connector.sync()

    assert (result.status, result.added, result.sources_failed) == ("partial", 1, 1)
    assert [("a" in w, "title" in w) for w in result.warnings] == [(True, True)]
    assert result.errors == ["source_id=b: source down"]
    assert await connector._read_checkpoint() == {"a": "v"}


async def test_a_run_with_warnings_only_is_a_success() -> None:
    result = await _Titled("a", untitled="a").sync()

    assert (result.status, result.errors, len(result.warnings)) == ("success", [], 1)


@pytest.mark.parametrize("concurrency", [1, 3], ids=["one-by-one", "side-by-side"])
async def test_a_source_whose_work_was_cancelled_counts_as_failed_and_is_read_again(concurrency) -> None:
    first = _Titled("abc", concurrency, raises={"b": asyncio.CancelledError()})

    result = await first.sync()

    assert (result.status, result.added, result.sources_failed, result.sources_done) == ("partial", 2, 1, 3)
    assert result.errors == ["source_id=b: its work was cancelled"]
    second = _Titled("abc", concurrency)
    assert (await second.sync()).status == "success"
    assert second.read == ["b"]


async def test_an_exception_that_ends_a_source_outside_its_work_is_reported() -> None:
    connector = _Titled("abc", concurrency=3)
    write = connector._write_checkpoint

    async def _fails_for_b(source_id: str, version: str = "") -> None:
        if source_id == "b":
            raise ValueError("bad")
        await write(source_id, version)

    connector._write_checkpoint = _fails_for_b

    result = await connector.sync()

    assert result.status == "partial"
    assert result.errors == ["source_id=b: ended with ValueError"]


@pytest.mark.parametrize("concurrency", [1, 3], ids=["one-by-one", "side-by-side"])
async def test_a_cancelled_run_still_ends_as_cancelled(concurrency) -> None:
    connector = _Titled("abc", concurrency)

    async def _never(source_id: str) -> ContentResult:
        connector.read.append(source_id)
        await asyncio.Event().wait()

    connector.fetch_content = _never
    run = asyncio.create_task(connector.sync())
    await eventually(lambda: len(connector.read) == concurrency, watch=run)
    run.cancel()

    with pytest.raises(asyncio.CancelledError):
        await run
