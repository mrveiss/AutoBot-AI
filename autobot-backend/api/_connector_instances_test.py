# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A cached connector instance is rebuilt when its settings or credential change (#24171)."""

import dataclasses
import json
from datetime import datetime, timezone
from functools import partial
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import fakeredis.aioredis
import pytest

from api import _connector_instances as instances
from api import _connector_keys as keys
from api import _connector_sync_claim as claims
from api import knowledge_connectors as mod
from autobot_shared.auth import OAuthRefreshAuth
from knowledge.connectors.gitlab import GitLabConnector
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.registry import ConnectorRegistry
from knowledge.connectors.scheduler import ConnectorScheduler
from knowledge.connectors.web_crawler import WebCrawlerConnector
from knowledge.schemas.connectors import UpdateConnectorRequest

_URL = "https://gl.example.org"
_OTHER_URL = "https://gl2.example.org"
_OLD = "old-fake-value"
_NEW = "new-fake-value"


def _cfg(key=_OLD, url=_URL, **extra) -> ConnectorConfig:
    config = {"gitlab_url": url, "key": key}
    return ConnectorConfig(connector_id="c1", connector_type="gitlab", name="n", config=config, **extra)


def _refresher(merge):
    return partial(
        instances.refresh_instance, load=mod._load_connector, merge=merge, record_failure=mod._record_failed_sync
    )


@pytest.fixture(autouse=True)
def _empty_registry():
    ConnectorRegistry.remove_instance("c1")
    yield
    ConnectorRegistry.remove_instance("c1")


@pytest.fixture
def redis():
    server = fakeredis.FakeServer()
    records = fakeredis.FakeRedis(server=server)
    leases = AsyncMock(return_value=fakeredis.aioredis.FakeRedis(server=server))
    with (
        patch.object(mod, "get_redis_client", return_value=records),
        patch.object(keys, "get_redis_client", return_value=records),
        patch.object(mod, "get_connector_scheduler", return_value=MagicMock(stop=AsyncMock())),
        patch("autobot_shared.leader_lease.get_async_redis_client", leases),
        patch("knowledge.connectors.sync_lease.get_async_redis_client", leases),
        patch("autobot_shared.url_safety.is_public_url_async", AsyncMock(return_value=True)),
    ):
        yield records


def _seed(redis, cfg) -> None:
    redis.set("connector:c1", json.dumps(keys.record_data(cfg)))


@pytest.mark.asyncio
async def test_the_same_settings_keep_the_instance():
    first = await instances.load_or_create_instance(_cfg())
    later = dataclasses.replace(first.config, last_sync_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert await instances.load_or_create_instance(later) is first and first.config is later


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [{"key": _NEW}, {"url": _OTHER_URL}], ids=["key", "address"])
async def test_a_changed_key_or_address_builds_a_new_instance(changed):
    first = await instances.load_or_create_instance(_cfg())
    wanted = dataclasses.replace(_cfg(**changed), created_at=first.config.created_at)
    second = await instances.load_or_create_instance(wanted)
    assert isinstance(second, GitLabConnector) and second is not first and ConnectorRegistry.get("c1") is second
    assert (second._token, second._base_url) == (changed.get("key", _OLD), changed.get("url", _URL))


@pytest.mark.asyncio
async def test_an_edit_gives_the_cached_instance_the_new_address(redis):
    _seed(redis, _cfg())
    await instances.load_or_create_instance(await mod._load_connector("c1"))

    await mod.update_connector("c1", UpdateConnectorRequest(config={"gitlab_url": _OTHER_URL}))

    assert ConnectorRegistry.get("c1")._base_url == _OTHER_URL


async def _scheduled_run() -> list:
    """The keys the scheduled sync ran with."""
    used = []

    async def sync(connector, incremental=False):
        used.append(connector._token)
        return MagicMock(errors=[], added=0, updated=0, deleted=0)

    with patch.object(GitLabConnector, "sync", sync):
        await ConnectorScheduler()._trigger_sync("c1")
    return used


@pytest.mark.asyncio
async def test_a_scheduled_sync_uses_an_edit_made_on_another_worker(redis):
    _seed(redis, _cfg())
    await instances.load_or_create_instance(await mod._load_connector("c1"))
    _seed(redis, _cfg(key=_NEW))

    assert await _scheduled_run() == [_NEW]


@pytest.mark.asyncio
async def test_a_scheduled_sync_builds_the_instance_this_worker_does_not_have(redis):
    _seed(redis, _cfg())

    assert await _scheduled_run() == [_OLD]


@pytest.mark.asyncio
async def test_an_instance_built_after_its_record_went_is_not_kept(redis):
    _seed(redis, _cfg())

    async def merge(cfg, auth_cls):
        redis.delete("connector:c1")
        return cfg

    await _refresher(merge=merge)("c1")

    assert ConnectorRegistry.get("c1") is None


@pytest.mark.asyncio
async def test_a_scheduled_sync_is_skipped_while_the_connector_is_changing(redis):
    _seed(redis, _cfg())
    await instances.load_or_create_instance(await mod._load_connector("c1"))
    async with claims.connector_write_lease("c1"):
        assert await _scheduled_run() == []


@pytest.mark.asyncio
async def test_health_hydration_leaves_a_built_instance_alone(redis):
    first = await instances.load_or_create_instance(_cfg())
    _seed(redis, _cfg(key=""))
    with patch.object(mod, "_list_connector_ids", AsyncMock(return_value=["c1"])):
        await mod._hydrate_all_instances()
    assert ConnectorRegistry.get("c1") is first and first._token == _OLD
    assert first.config.config["key"] == _OLD


@pytest.mark.asyncio
async def test_a_failed_rebuild_is_tried_again_on_the_next_load():
    def web(url):
        return ConnectorConfig(
            connector_id="c1", connector_type="web_crawler", name="n", config={"urls": [url], "_version": 2}
        )

    first = await instances.load_or_create_instance(web(_URL))
    wanted = dataclasses.replace(web(_OTHER_URL), created_at=first.config.created_at)
    with patch.object(WebCrawlerConnector, "__init__", side_effect=ValueError("cannot be built")):
        await instances.rebuild_after_edit(wanted, AsyncMock(return_value=wanted))
        with pytest.raises(ValueError):
            await instances.load_or_create_instance(wanted)
    assert await instances.load_or_create_instance(wanted) is not first


@pytest.mark.asyncio
async def test_an_edit_of_an_oauth_record_leaves_the_rebuild_to_the_next_load():
    first = await instances.load_or_create_instance(_cfg())
    merge = AsyncMock()

    await instances.rebuild_after_edit(_cfg(url=_OTHER_URL, auth_type=OAuthRefreshAuth.__name__), merge)

    merge.assert_not_awaited()
    assert ConnectorRegistry.get("c1") is first


@pytest.mark.asyncio
async def test_a_scheduled_sync_whose_refresh_fails_is_recorded(redis):
    _seed(redis, _cfg())
    await instances.load_or_create_instance(await mod._load_connector("c1"))
    refused = AsyncMock(side_effect=RuntimeError("revoked " + _NEW))

    with (
        patch.object(mod, "_append_history", AsyncMock()) as history,
        patch.object(ConnectorRegistry, "_refresher", _refresher(merge=refused)),
    ):
        assert await _scheduled_run() == []

    ((_, entry),) = [call.args for call in history.await_args_list]
    assert entry["status"] == "failed"
    assert entry["errors"] == ["The sync failed while loading its credentials. See the backend log."]
