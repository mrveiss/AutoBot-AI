# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The recovery recommender reads and records its patterns through the async client (#24525)."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

# The root conftest stubs ``orchestration.causal_error_recovery``: load the file under its own name.
_PATH = Path(__file__).with_name("causal_error_recovery.py")
_SPEC = importlib.util.spec_from_file_location("_causal_recovery_24525", _PATH)
_module = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _module
_SPEC.loader.exec_module(_module)
del sys.modules[_SPEC.name]  # only needed while its dataclasses are built
CausalErrorRecovery = _module.CausalErrorRecovery


@pytest.mark.asyncio
async def test_pattern_frequency_is_awaited():
    recovery = CausalErrorRecovery()
    recovery._redis = MagicMock(get=AsyncMock(return_value="3"))

    assert await recovery._check_pattern("abc") == (3, True)
    recovery._redis.get.assert_awaited_once()


@pytest.mark.asyncio
async def test_recording_an_attempt_awaits_every_write():
    redis = MagicMock(incr=AsyncMock(), expire=AsyncMock(), set=AsyncMock(), hset=AsyncMock())
    recovery = CausalErrorRecovery()
    recovery._redis = redis
    plan = SimpleNamespace(causal_chain="a -> b")

    await recovery.record_recovery_attempt(plan, SimpleNamespace(value="retry"), success=True)

    redis.incr.assert_awaited_once()
    redis.set.assert_awaited_once()
    redis.hset.assert_awaited_once()
    assert redis.expire.await_count == 2
