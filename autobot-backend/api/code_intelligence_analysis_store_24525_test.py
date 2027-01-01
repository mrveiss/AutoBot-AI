# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Latest-analysis pointers are read in one HMGET (#24525)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from api import code_intelligence_analysis_store as store


@pytest.mark.asyncio
async def test_latest_pointers_are_read_with_one_command():
    redis = MagicMock(hmget=AsyncMock(return_value=["kept", "kept"]), hget=AsyncMock())

    await store._repoint_latest(redis, {"a.py", "b.py", None}, {"gone"})

    redis.hmget.assert_awaited_once()
    assert sorted(redis.hmget.await_args.args[1]) == ["a.py", "b.py"]
    redis.hget.assert_not_awaited()
