# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A task's event payloads are dropped with one DEL (#24525)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from events import stream_writes


@pytest.mark.asyncio
async def test_event_payloads_are_deleted_in_one_command():
    redis = MagicMock(delete=AsyncMock())
    config = MagicMock(event_hash_prefix="event:", task_stream_prefix="task:")

    with patch.object(stream_writes, "drop_task_index", AsyncMock()):
        await stream_writes.delete_task_data(redis, config, "t1", ["a", "b"])

    assert [call.args for call in redis.delete.await_args_list] == [("event:a", "event:b"), ("task:t1",)]


@pytest.mark.asyncio
async def test_a_task_without_events_sends_no_empty_delete():
    redis = MagicMock(delete=AsyncMock())

    with patch.object(stream_writes, "drop_task_index", AsyncMock()):
        await stream_writes.delete_task_data(redis, MagicMock(task_stream_prefix="task:"), "t1", [])

    redis.delete.assert_awaited_once_with("task:t1")
