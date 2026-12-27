# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tracker's figures reach Redis and come back from it (#23835).

The store is an async fake that keeps values, so a sync client, or a call that is never awaited, fails here as it
would in production. A ``MagicMock`` client accepted both.
"""

import logging
from collections import Counter
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest

import project_state_tracking as package
import project_state_tracking.tracker as tracker_module
from api import analytics_behavior
from autobot_shared.logging_once import reset_log_once
from autobot_shared.redis_client import RedisDatabase
from project_state_tracking import counters, metrics


@pytest.fixture
def redis(monkeypatch):
    client = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True)

    async def connect(database):
        assert database is RedisDatabase.METRICS
        return client

    monkeypatch.setattr(counters, "get_async_redis_client", connect)
    return client


@pytest.fixture(autouse=True)
def fixed_hour(monkeypatch):
    """One moment for the whole test, so a write and its read never fall into different hours."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 27, 12, 30, tzinfo=tz)

    monkeypatch.setattr(counters, "datetime", Clock)


@pytest.fixture(autouse=True)
def session(monkeypatch):
    counted = Counter()
    for module in (counters, metrics):
        monkeypatch.setattr(module, "session_counts", counted)
    return counted


@pytest.fixture(autouse=True)
def nothing_logged_yet():
    reset_log_once(counters.logger)
    yield
    reset_log_once(counters.logger)


@pytest.fixture
def no_redis(monkeypatch):
    monkeypatch.setattr(counters, "get_async_redis_client", AsyncMock(return_value=None))


@pytest.fixture
def tracker(monkeypatch):
    """A tracker with real counting and none of its database, validator or background work."""
    instance = object.__new__(tracker_module.ProjectStateTracker)
    instance.error_boundary_manager = None
    instance.record_state_change = AsyncMock()
    monkeypatch.setattr(package, "get_state_tracker", lambda: instance)
    return instance


async def _stored(client, metric: str) -> int:
    return int(await client.get(counters.hourly_key(metric)) or 0)


async def test_each_kind_raises_its_own_counter(redis, tracker):
    await package.track_system_error(ValueError("x"))
    await package.track_api_request("/api/items", "GET", 200)
    await package.track_api_request("/api/items", "GET", 404)
    await package.track_user_action("chat:click", "someone")

    assert [await _stored(redis, m) for m in ("error_count", "api_calls", "user_interactions")] == [1, 2, 1]
    for metric in ("error_count", "api_calls", "user_interactions"):
        assert 0 < await redis.ttl(counters.hourly_key(metric)) <= counters.TTL_24_HOURS


async def test_counting_builds_no_tracker(redis, monkeypatch):
    built = MagicMock()
    monkeypatch.setattr(package, "get_state_tracker", built)
    await package.track_api_request("/api/items", "GET", 200)
    await package.track_user_action("chat:click")
    built.assert_not_called()


async def test_a_significant_action_is_counted_once_and_logged(redis, tracker):
    await package.track_user_action("login", "someone")
    assert await _stored(redis, "user_interactions") == 1
    tracker.record_state_change.assert_awaited_once()


async def test_a_call_the_server_failed_counts_as_an_error_too(redis, tracker, session):
    for status in (200, 404, 500, 503):
        await package.track_api_request("/api/items", "GET", status)

    assert (await _stored(redis, "api_calls"), await _stored(redis, "error_count")) == (4, 2)
    assert session == {"api_calls": 4, "error_count": 2}
    tracker.record_state_change.assert_not_awaited()  # a failed request is counted, not written into the state log


async def test_the_figures_are_read_back_from_the_counters(redis, tracker):
    await redis.set(counters.hourly_key("api_calls"), 8)
    await redis.set(counters.hourly_key("api_calls", hours_ago=5), 30)
    await redis.set(counters.hourly_key("api_calls", hours_ago=24), 1000)
    await redis.set(counters.hourly_key("error_count"), 2)
    await redis.set(counters.hourly_key("user_interactions", hours_ago=23), 7)

    summary = await tracker.get_metrics_summary()

    assert summary["api_tracking"]["total_api_calls_24h"] == 38
    assert summary["error_tracking"]["current_error_rate"] == 25.0
    assert summary["user_interactions"]["total_interactions_24h"] == 7
    assert summary["system_health"]["redis_connected"] is True


async def test_without_redis_the_figures_fall_back_and_nothing_raises(no_redis, tracker):
    await package.track_api_request("/api/items", "GET", 500)
    await package.track_user_action("chat:click")

    summary = await tracker.get_metrics_summary()

    assert summary["api_tracking"]["total_api_calls_24h"] == 1
    assert summary["user_interactions"]["total_interactions_24h"] == 1
    assert summary["error_tracking"]["current_error_rate"] == 0.0
    assert summary["system_health"]["redis_connected"] is False


async def test_a_failing_redis_is_reported_by_kind_only(monkeypatch, caplog, session):
    monkeypatch.setattr(counters, "get_async_redis_client", AsyncMock(side_effect=ConnectionError("host and port")))
    await counters.raise_counters("api_calls")
    assert await metrics.get_api_calls_count() == session["api_calls"] == 1
    assert await counters.counters_available() is False
    assert "ConnectionError" in caplog.text
    assert "host and port" not in caplog.text


async def test_an_outage_is_one_error_line_and_the_next_outage_another(redis, monkeypatch, caplog):
    working = counters.get_async_redis_client
    failing = AsyncMock(side_effect=ConnectionError("down"))

    async def errors_after(connect) -> int:
        monkeypatch.setattr(counters, "get_async_redis_client", connect)
        await counters.raise_counters("api_calls")
        return sum(r.name == counters.logger.name and r.levelno == logging.ERROR for r in caplog.records)

    assert [await errors_after(c) for c in (failing, failing, working, failing, failing)] == [1, 1, 1, 2, 2]
    assert await _stored(redis, "api_calls") == 1


@pytest.mark.parametrize("stored", [True, False])
async def test_a_stored_user_event_is_counted_once_and_never_as_a_login(monkeypatch, stored):
    count = AsyncMock()
    monkeypatch.setattr(analytics_behavior, "track_user_action", count)
    monkeypatch.setattr(
        analytics_behavior,
        "get_behavior_analytics",
        lambda: SimpleNamespace(track_event=AsyncMock(return_value=stored)),
    )
    event = analytics_behavior.TrackEventRequest(event_type="login", feature="chat", user_id="somebody-else")

    await analytics_behavior.track_user_event(event, current_user={"username": "me"})

    if stored:
        count.assert_awaited_once_with("chat:login")
    else:
        count.assert_not_awaited()
