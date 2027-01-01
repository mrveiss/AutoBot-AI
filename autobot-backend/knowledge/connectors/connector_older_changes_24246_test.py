# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24246: what changed about older records is seen by an incremental run."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis

from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.slack import SlackConnector

SINCE = datetime(2026, 1, 10, tzinfo=timezone.utc)
_DAY = 86400


@pytest.fixture(autouse=True)
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    return fake


def _ts(days: float) -> str:
    return "%f" % (SINCE.timestamp() + days * _DAY)


def _config(**config) -> ConnectorConfig:
    return ConnectorConfig(connector_id="c1", connector_type="t", name="t", config=config)


@pytest.mark.parametrize(
    "message, read",
    [
        ({"ts": _ts(-1), "edited": {"ts": _ts(0.5)}}, True),
        ({"ts": _ts(-1), "latest_reply": _ts(0.5)}, True),
        ({"ts": _ts(0.5)}, True),
        ({"ts": _ts(-1)}, False),
        ({"ts": _ts(-1), "edited": {"ts": _ts(-0.5)}, "latest_reply": _ts(-0.5)}, False),
    ],
    ids=["edited-since", "answered-since", "posted-since", "untouched", "touched-before"],
)
async def test_an_incremental_run_reads_what_was_touched_since_the_last_one(monkeypatch, message, read) -> None:
    monkeypatch.setattr("knowledge.connectors.slack.SLACK_LOOKBACK_DAYS", 2)
    connector = SlackConnector(_config(channel_ids=["C1"]))
    connector._history = AsyncMock(return_value=[message])

    changes = await connector.detect_changes(SINCE)

    assert bool(changes) is read
    assert connector._history.await_args.kwargs["oldest"] == _ts(-2), "the listing begins the set span earlier"


async def test_a_full_run_lists_from_the_start() -> None:
    connector = SlackConnector(_config(channel_ids=["C1"]))
    connector._history = AsyncMock(return_value=[{"ts": "1"}])

    assert len(await connector.detect_changes(None)) == 1
    assert connector._history.await_args.kwargs["oldest"] == "0"


@pytest.mark.parametrize("hours_behind", [0, -7, 5])
def test_the_jira_query_asks_for_a_span_whatever_zone_the_time_is_in(monkeypatch, hours_behind) -> None:
    """Jira reads a date and time in the zone of the account that asks; a span needs none."""
    monkeypatch.setattr("knowledge.connectors.jira.now_utc", lambda: SINCE + timedelta(minutes=30, seconds=1))
    connector = JiraConnector(_config(project_keys=["P", "Q"]))
    since = SINCE.astimezone(timezone(timedelta(hours=hours_behind)))

    assert connector._build_jql(since=since) == 'project in (P,Q) AND updated >= "-32m"'
