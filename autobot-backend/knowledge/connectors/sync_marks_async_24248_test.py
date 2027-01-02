# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24248: connectors keep their notes over the asynchronous Redis client, under the same keys as before."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fakeredis.aioredis import FakeRedis

from knowledge.connectors.gitlab import GiteaConnector
from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.notion import NotionConnector
from knowledge.connectors.onedrive import OneDriveConnector


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    blocking = MagicMock(side_effect=AssertionError("the synchronous client was asked for"))
    monkeypatch.setattr("autobot_shared.redis_client.get_redis_client", blocking)
    yield fake
    blocking.assert_not_called()


def _config() -> ConnectorConfig:
    return ConnectorConfig(connector_id="c1", connector_type="t", name="t", config={})


@pytest.mark.parametrize(
    "connector, key",
    [
        (JiraConnector, "connector:jira:ts:c1:s1"),
        (GiteaConnector, "connector:gitlab:ts:c1:s1"),
        (OneDriveConnector, "connector:onedrive:ts:c1:s1"),
    ],
)
async def test_a_time_noted_before_the_update_is_read_and_written_under_the_same_key(redis, connector, key) -> None:
    await redis.set(key, "2026-01-01")
    made = connector(_config())

    assert await made._load_ts("s1") == "2026-01-01"
    await made._store_ts("s1", "2026-02-02")
    assert await redis.get(key) == b"2026-02-02"
    assert 0 < await redis.ttl(key) <= 30 * 86400


async def test_the_hash_of_a_notion_page_is_written_under_the_same_key(redis) -> None:
    await NotionConnector(_config())._store_hash("p1", "digest")

    assert await redis.get("connector:notion:hash:p1") == b"digest"
    assert await redis.ttl("connector:notion:hash:p1") == -1
