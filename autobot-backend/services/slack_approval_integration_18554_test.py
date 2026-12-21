# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SlackApprovalManager runs its Redis calls through the shared circuit breaker (#18554)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.circuit_breaker import CircuitBreaker, CircuitState
from services import slack_approval_integration as mod
from services.slack_approval_integration import SlackApprovalManager


class _FakeRedis:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.store: dict[str, str] = {}

    async def set(self, key, value, ex=None):
        if self.fail:
            raise ConnectionError("down")
        self.store[key] = value

    async def get(self, key):
        if self.fail:
            raise ConnectionError("down")
        return self.store.get(key)


def _patch_client(client):
    return patch.object(mod, "get_async_redis_client", AsyncMock(return_value=client))


def test_uses_the_shared_breaker_with_env_backed_thresholds():
    manager = SlackApprovalManager()
    assert isinstance(manager._breaker, CircuitBreaker)
    assert manager._breaker.config.failure_threshold == mod._BREAKER_FAILURE_THRESHOLD == 3
    assert manager._breaker.config.recovery_timeout == mod._BREAKER_RECOVERY_TIMEOUT_S == 60.0


@pytest.mark.asyncio
async def test_store_then_load_roundtrip():
    client = _FakeRedis()
    manager = SlackApprovalManager()
    with _patch_client(client):
        thread_id = await manager.store_approval_thread("n", "w", "C1", approval_context={"a": 1})
        record = await manager.load_approval_thread(thread_id)
    assert record["channel_id"] == "C1" and record["context"] == {"a": 1}


@pytest.mark.asyncio
async def test_opens_after_threshold_failures_and_skips_redis():
    client = _FakeRedis(fail=True)
    manager = SlackApprovalManager()
    with _patch_client(client) as getter:
        for _ in range(mod._BREAKER_FAILURE_THRESHOLD):
            assert await manager.store_approval_thread("n", "w", "C1") is None
        assert manager._breaker.state == CircuitState.OPEN
        calls = getter.await_count
        assert await manager.store_approval_thread("n", "w", "C1") is None
        assert await manager.load_approval_thread("x") is None
        assert await manager.manage_channel_mapping("ws", "wf", "C1") is False
        assert getter.await_count == calls  # open breaker never reached Redis


@pytest.mark.asyncio
async def test_missing_client_counts_as_a_failure():
    manager = SlackApprovalManager()
    with _patch_client(None):
        assert await manager.store_approval_thread("n", "w", "C1") is None
    assert manager._breaker.failure_count == 1


@pytest.mark.asyncio
async def test_malformed_json_is_not_a_breaker_failure():
    client = _FakeRedis()
    client.store[f"{mod._APPROVAL_THREAD_PREFIX}:t"] = "{not json"
    manager = SlackApprovalManager()
    with _patch_client(client):
        assert await manager.load_approval_thread("t") is None
    assert manager._breaker.failure_count == 0


@pytest.mark.asyncio
async def test_channel_mapping_set_get_and_unknown_operation():
    client = _FakeRedis()
    manager = SlackApprovalManager()
    with _patch_client(client):
        assert await manager.manage_channel_mapping("ws", "wf", "C1", "get") is False
        assert await manager.manage_channel_mapping("ws", "wf", "C1", "set") is True
        assert await manager.manage_channel_mapping("ws", "wf", "C1", "get") is True
        assert await manager.manage_channel_mapping("ws", "wf", "C1", "bogus") is False
    stored = json.loads(client.store[f"{mod._CHANNEL_MAPPING_PREFIX}:ws:wf"])
    assert stored["channel_id"] == "C1"


@pytest.mark.asyncio
async def test_success_closes_half_open_breaker(monkeypatch):
    client = _FakeRedis(fail=True)
    manager = SlackApprovalManager()
    with _patch_client(client):
        for _ in range(mod._BREAKER_FAILURE_THRESHOLD):
            await manager.store_approval_thread("n", "w", "C1")
        manager._breaker.last_failure_time -= mod._BREAKER_RECOVERY_TIMEOUT_S + 1
        client.fail = False
        assert await manager.store_approval_thread("n", "w", "C1") is not None
    assert manager._breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_failure_in_half_open_reopens_at_once_and_next_call_skips_redis():
    """Pins the intended change from the hand-rolled breaker: one failed probe reopens."""
    client = _FakeRedis(fail=True)
    manager = SlackApprovalManager()
    with _patch_client(client) as getter:
        for _ in range(mod._BREAKER_FAILURE_THRESHOLD):
            await manager.store_approval_thread("n", "w", "C1")
        manager._breaker.last_failure_time -= mod._BREAKER_RECOVERY_TIMEOUT_S + 1
        assert await manager.store_approval_thread("n", "w", "C1") is None  # the probe fails
        assert manager._breaker.state == CircuitState.OPEN
        calls = getter.await_count
        assert await manager.store_approval_thread("n", "w", "C1") is None
        assert getter.await_count == calls  # reopened without needing 3 more failures
