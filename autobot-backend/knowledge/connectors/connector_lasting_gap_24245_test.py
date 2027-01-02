# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24245: a listing refused for good must not make the runs after it read, or skip, the wrong sources."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fakeredis.aioredis import FakeRedis

from api import knowledge_connectors as mod
from autobot_shared.ssot_constants import TTL_1_MINUTE
from autobot_shared.time_utils import now_utc
from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.listing import listing_cut_short
from knowledge.connectors.models import ChangeInfo, ConnectorConfig, SyncResult
from knowledge.connectors.onedrive import OneDriveConnector
from knowledge.connectors.sync_lease import ConnectorSyncLeaseLost
from knowledge.schemas import ConnectorHistoryResponse

_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    return fake


def _config(**config) -> ConnectorConfig:
    return ConnectorConfig(connector_id="c1", connector_type="t", name="t", config=config, last_sync_at=_NOW)


@pytest.mark.parametrize("cls", [JiraConnector, OneDriveConnector])
async def test_a_mark_that_is_looked_up_gets_another_lifetime(redis, cls) -> None:
    connector = cls(_config())
    await redis.set(connector._ts_redis_key("s1"), "v1", ex=TTL_1_MINUTE)

    assert await connector._load_ts("s1") == "v1"
    assert await redis.ttl(connector._ts_redis_key("s1")) > 86400


def _gapped(connector: JiraConnector, gap: bool) -> JiraConnector:
    """A run that lists one source without a version and one with, beside a listing that is refused or not."""
    changes = [
        ChangeInfo(source_id=name, change_type="modified", timestamp=_NOW, version=version)
        for name, version in (("bare", ""), ("versioned", "v1"))
    ]

    async def _detect(since=None):
        if gap:
            listing_cut_short(connector.logger, "project P")
        return changes

    connector.detect_changes = _detect
    connector._read_and_store = AsyncMock(return_value=True)
    return connector


async def _left_by_a_cut_off_run(connector: JiraConnector) -> None:
    await connector._write_checkpoint("bare")  # without a version: dated, so that it counts for a while (#24392)
    await connector._write_checkpoint("versioned", "v1")


async def test_with_a_gap_a_cut_off_run_is_resumed_once_and_then_read_again(redis) -> None:
    connector = _gapped(JiraConnector(_config()), gap=True)
    key = connector._checkpoint_key()
    await _left_by_a_cut_off_run(connector)
    await redis.expire(key, TTL_1_MINUTE)

    assert (await connector.sync()).status == "partial"

    connector._read_and_store.assert_not_awaited()
    assert await redis.hkeys(key) == [b"versioned"]  # nothing left that a later run would skip it for
    assert await redis.ttl(key) > 3600
    await connector.sync()
    assert [call.args[0].source_id for call in connector._read_and_store.await_args_list] == ["bare"]


async def test_without_a_gap_the_checkpoint_counts_as_before(redis) -> None:
    connector = _gapped(JiraConnector(_config()), gap=False)
    await _left_by_a_cut_off_run(connector)

    assert (await connector.sync()).status == "success"
    connector._read_and_store.assert_not_awaited()


async def test_the_error_names_the_projects_that_were_asked_for() -> None:
    connector = JiraConnector(_config(project_keys=["P", "Q"]))
    connector._post = AsyncMock(return_value={"status_code": 400, "body": {}})

    result = await connector.sync()

    assert "listing not read to its end: Jira search of projects P, Q (HTTP 400)" in result.errors


async def test_after_a_failed_source_the_ones_without_a_version_are_read_again(redis) -> None:
    connector = JiraConnector(_config())
    changes = [
        ChangeInfo(source_id=name, change_type="modified", timestamp=_NOW, version=version)
        for name, version in (("bare", ""), ("versioned", "v1"), ("broken", ""))
    ]
    connector.detect_changes = AsyncMock(return_value=changes)
    read = []

    async def _read(change, _result) -> bool:
        read.append(change.source_id)
        return change.source_id != "broken"

    connector._read_and_store = _read

    assert (await connector.sync()).status == "partial"
    read.clear()
    await connector.sync()

    assert sorted(read) == ["bare", "broken"]


@pytest.mark.parametrize("fails", ["the-listing", "a-part-of-it"])
async def test_a_run_that_did_not_list_a_source_leaves_no_mark_to_skip_it_by(redis, fails) -> None:
    connector = JiraConnector(_config())
    bare = ChangeInfo(source_id="bare", change_type="modified", timestamp=_NOW, version="")
    await _left_by_a_cut_off_run(connector)

    async def _without_it(since=None):
        if fails == "the-listing":
            raise RuntimeError("source down")
        listing_cut_short(connector.logger, "project P")
        return []

    connector.detect_changes = _without_it
    connector._read_and_store = AsyncMock(return_value=True)
    assert (await connector.sync()).status in ("partial", "failed")
    assert await redis.hkeys(connector._checkpoint_key()) == [b"versioned"]

    connector.detect_changes = AsyncMock(return_value=[bare])  # it changed since, and nothing tells so
    assert (await connector.sync()).status == "success"
    connector._read_and_store.assert_awaited_once()


async def test_a_run_that_lost_its_lease_keeps_the_marks_for_the_run_that_resumes_it(redis) -> None:
    connector = JiraConnector(_config())
    await redis.hset(connector._checkpoint_key(), "bare", "")
    connector.detect_changes = AsyncMock(side_effect=ConnectorSyncLeaseLost())

    assert (await connector.sync()).status == "failed"
    assert await redis.hkeys(connector._checkpoint_key()) == [b"bare"]


# ===== #24337: the sync history carries the warnings of a run, as it carries its errors =====


async def _history_entry(**outcome) -> dict:
    """The entry that one background run of a connector leaves behind."""
    started = now_utc()
    run = SyncResult(connector_id="c1", started_at=started, completed_at=started, **outcome)
    patches = {
        "_load_connector": AsyncMock(return_value=MagicMock(connector_type="web_crawler")),
        "_cfg_with_credentials": AsyncMock(),
        "_load_or_create_instance": AsyncMock(return_value=MagicMock(sync=AsyncMock(return_value=run))),
        "drop_if_deleted": AsyncMock(return_value=False),
        "record_last_sync": AsyncMock(return_value=True),
        "_append_history": AsyncMock(),
    }
    lease = patch("api._connector_sync_claim.connector_write_lease", lambda _connector_id: nullcontext())
    with patch.multiple(mod, **patches), lease:
        await mod._run_sync_background.__wrapped__("c1", False)
    return patches["_append_history"].await_args.args[1]


@pytest.mark.parametrize(
    "warnings, errors", [(["The title is empty"], []), ([], ["a page"])], ids=["warned", "contrast-error"]
)
async def test_an_entry_holds_the_warnings_and_the_errors_apart(warnings, errors) -> None:
    status = "partial" if errors else "success"

    entry = await _history_entry(status=status, warnings=warnings, errors=errors)

    served = ConnectorHistoryResponse(connector_id="c1", history=[entry], total=1).history[0]
    assert (served.status, served.warnings, served.errors) == (status, warnings, errors)


def test_an_entry_stored_without_warnings_still_loads() -> None:
    old = {"connector_id": "c1", "started_at": "2026-12-01T00:00:00+00:00", "status": "success", "errors": []}

    assert ConnectorHistoryResponse(connector_id="c1", history=[old], total=1).history[0].warnings is None
