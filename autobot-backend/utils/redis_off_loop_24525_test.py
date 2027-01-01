# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Alerts, query history and document versions keep Redis off the event loop (#24525)."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from models.document_version import DocumentChangeTracker
from services.nl_database_service import NLDatabaseService
from testkit.thread_recorder import ThreadRecorder
from utils.monitoring_alerts import Alert, AlertStatus, RedisNotificationChannel


def _alert() -> Alert:
    now = datetime.now(tz=timezone.utc)
    return Alert("r", "name", "cpu", 1.0, 0.5, MagicMock(value="high"), AlertStatus.ACTIVE, "m", now, now)


@pytest.mark.asyncio
async def test_alert_notifications_publish_off_the_loop():
    channel = RedisNotificationChannel("redis", {"enabled": True})
    channel.redis_client = redis = ThreadRecorder(MagicMock())

    assert await channel.send_alert(_alert())
    assert await channel.send_recovery(_alert())

    assert redis.names() == ["publish", "publish"]
    assert redis.on_this_thread() == []


@pytest.mark.asyncio
async def test_document_host_reads_and_change_events_run_off_the_loop():
    redis = ThreadRecorder(MagicMock())
    tracker = DocumentChangeTracker(redis)

    await tracker.get_host_documents("m1")
    await tracker.get_document_hosts("d1")
    await tracker.emit_change_event(MagicMock())

    assert redis.names() == ["smembers", "smembers", "xadd"]
    assert redis.on_this_thread() == []


@pytest.mark.asyncio
async def test_query_history_uses_the_async_client():
    redis = MagicMock(lrange=AsyncMock(return_value=['{"q": 1}']), lpush=AsyncMock(), ltrim=AsyncMock())
    service = NLDatabaseService.__new__(NLDatabaseService)
    with patch("services.nl_database_service.get_async_redis_client", return_value=redis):
        await service._save_history({"q": 1}, "u")
        assert await service.get_query_history("u") == [{"q": 1}]

    assert redis.lpush.await_count == redis.ltrim.await_count == 2
