# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each converted listing returns the same records from a seeded keyspace without ``KEYS`` (#18999).

Every client here refuses ``keys``, so a place that still asks for it answers empty or raises.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import fakeredis.aioredis
import pytest

from autobot_shared import redis_scan


def _refuse(*_args, **_kwargs):
    raise AssertionError("KEYS blocks the server")


@pytest.fixture
def sync_redis():
    client = fakeredis.FakeRedis(decode_responses=True)
    client.keys = _refuse
    return client


@pytest.fixture
def async_redis():
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    client.keys = _refuse
    return client


def test_the_sync_walk_returns_each_matching_key_once(monkeypatch):
    monkeypatch.setattr(redis_scan, "REDIS_SCAN_COUNT", 2)
    client = MagicMock()
    client.scan_iter.return_value = iter(["a:1", "a:2", "a:1"])

    assert redis_scan.scan_keys_sync(client, "a:*") == ["a:1", "a:2"]
    client.scan_iter.assert_called_once_with(match="a:*", count=2)


@pytest.mark.asyncio
async def test_deleting_in_batches_removes_the_given_keys_and_no_other(monkeypatch, async_redis):
    monkeypatch.setattr(redis_scan, "REDIS_SCAN_COUNT", 2)
    for key in ("a:1", "a:2", "a:3", "b:1"):
        await async_redis.set(key, "x")

    assert await redis_scan.delete_keys(async_redis, ["a:1", "a:2", "a:3"]) == 3
    assert await redis_scan.delete_keys(async_redis, []) == 0
    assert await async_redis.exists("b:1") == 1


def test_peer_listings(tmp_path, sync_redis):
    from a2a.trust_score import TrustScoreManager

    manager = TrustScoreManager(sqlite_path=tmp_path / "audit.db")
    manager._redis = lambda: sync_redis
    manager.record_success("peer-b")
    manager.record_success("peer-a")
    sync_redis.set("a2a:trust:old", json.dumps({"peer_id": "old"}))

    assert [record.peer_id for record in manager.list_peers()] == ["peer-a", "peer-b"]
    assert [row["peer_id"] for row in manager.list_legacy_peers()] == ["old"]


@pytest.mark.asyncio
async def test_conflict_listing(async_redis):
    from api import knowledge_grounding

    for name, stamp in (("c1", "100.0"), ("c2", "200.0")):
        await async_redis.hset(f"conflict:{name}", mapping={"status": "pending", "timestamp": stamp})
    with patch("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=async_redis)):
        result = await knowledge_grounding.list_conflicts(
            status="pending", severity=None, limit=20, offset=0, current_user="tester", req=None
        )

    assert [conflict["conflict_id"] for conflict in result["conflicts"]] == ["c2", "c1"]


def test_pattern_evolution_by_type_and_for_all_types(sync_redis):
    from api.analytics_evolution import _fetch_patterns

    prefix = "evolution:s:patterns:"
    sync_redis.set(f"{prefix}god:2026-01-01", json.dumps({"count": 1}))
    sync_redis.set(f"{prefix}long:2026-01-02", json.dumps({"count": 2}))
    sync_redis.zadd(f"{prefix}god:timeline", {f"{prefix}god:2026-01-01": 1})
    sync_redis.zadd(f"{prefix}gone:timeline", {"expired": 1})
    sync_redis.set("evolution:other:patterns:god:2026-01-01", json.dumps({"count": 9}))

    assert _fetch_patterns(sync_redis, prefix, None) == {"god": [{"count": 1}], "long": [{"count": 2}], "gone": []}
    assert _fetch_patterns(sync_redis, prefix, "god") == {"god": [{"count": 1}]}


def _error_manager(sync_redis):
    for number in (1, 2):
        sync_redis.set(f"autobot:errors:{number}", json.dumps({"error_id": str(number), "timestamp": number}))
    sync_redis.set("autobot:other", "kept")
    return MagicMock(redis_client=sync_redis)


@pytest.mark.asyncio
async def test_recent_errors_and_clearing_them(sync_redis):
    from api import error_monitoring

    collector = MagicMock(get_resolved_ids=AsyncMock(return_value=set()))
    with (
        patch.object(error_monitoring, "get_error_boundary_manager", return_value=_error_manager(sync_redis)),
        patch.object(error_monitoring, "get_metrics_collector", return_value=collector),
    ):
        recent = await error_monitoring.get_recent_errors(limit=20)
        cleared = await error_monitoring.clear_error_history()

    assert [error["error_id"] for error in recent["data"]["errors"]] == ["2", "1"]
    assert cleared["message"] == "Cleared 2 error records"
    assert sorted(sync_redis.scan_iter()) == ["autobot:other"]


def test_error_statistics_read(sync_redis):
    from autobot_shared.error_boundaries.boundary_manager import ErrorBoundaryManager

    _error_manager(sync_redis)
    errors = ErrorBoundaryManager(redis_client=sync_redis)._fetch_recent_errors_from_redis()

    assert sorted(error["error_id"] for error in errors) == ["1", "2"]


def test_cross_worker_router_results(sync_redis):
    from initialization.router_registry import feature_routers

    for pid, loaded in (("11", True), ("12", False)):
        entry = {"name": "chat", "loaded": loaded, "error": None if loaded else "boom"}
        sync_redis.set(f"{feature_routers._REDIS_KEY_PREFIX}{pid}", json.dumps([entry]))
    sync_redis.get = _refuse  # one MGET, not a GET per worker
    with patch("autobot_shared.redis_client.get_redis_client", return_value=sync_redis):
        result = feature_routers.get_cross_worker_load_results()

    assert result["redis_available"] is True
    assert sorted(result["workers"]) == ["11", "12"]
    assert result["aggregated"][0]["loaded"] is False


@pytest.mark.asyncio
async def test_all_agents_metrics(async_redis):
    from services.agent_analytics import AgentAnalytics

    analytics = AgentAnalytics()
    analytics._redis = async_redis
    for agent, total in (("quiet", "1"), ("busy", "5")):
        await async_redis.hset(f"{analytics.AGENT_METRICS_KEY}:{agent}", mapping={"total_tasks": total})

    assert [metrics.agent_id for metrics in await analytics.get_all_agents_metrics()] == ["busy", "quiet"]


@pytest.mark.asyncio
async def test_plan_eviction_by_worker_and_by_prefix(async_redis):
    from services.npu_pipeline import invalidation, plan_cache

    for plan in ("m1:w1", "m1:w2", "m2:w2"):
        await async_redis.set(f"npu:pipeline:{plan}", "[]")
    factory = AsyncMock(return_value=async_redis)
    with (
        patch.object(invalidation, "get_async_redis_client", factory),
        patch.object(plan_cache, "get_async_redis_client", factory),
    ):
        assert await invalidation.PlanInvalidationHandler()._evict_plans_for_worker("w1") == 1
        assert await plan_cache.RedisShardPlanCache().delete_by_prefix("m1") == 1

    assert [key async for key in async_redis.scan_iter()] == ["npu:pipeline:m2:w2"]


@pytest.mark.asyncio
async def test_checkpoint_listing_loading_and_deleting(tmp_path):
    from utils.long_running_operations.checkpoint_manager import OperationCheckpointManager

    client = fakeredis.aioredis.FakeRedis(decode_responses=False)  # the client this manager is given
    client.keys = _refuse
    manager = OperationCheckpointManager(redis_client=client)
    manager.checkpoint_dir = tmp_path
    for checkpoint_id, operation in (("c1", "op"), ("c2", "op"), ("c3", "other")):
        await manager.save_checkpoint(operation, checkpoint_id, 10.0, {})
    for path in tmp_path.glob("*.json"):
        path.unlink()  # only the Redis copy is left to answer

    assert [point.checkpoint_id for point in await manager.list_checkpoints("op")] == ["c1", "c2"]
    assert (await manager.load_checkpoint("c2")).operation_id == "op"
    assert await manager.delete_checkpoint("c2") is True
    assert [point.checkpoint_id for point in await manager.list_checkpoints("op")] == ["c1"]


@pytest.mark.asyncio
async def test_runtime_bag_keys(async_redis):
    from autobot_shared.coordination import shared_runtime_bag

    for key in ("runtime_bag:ns:a", "runtime_bag:ns:b", "runtime_bag:elsewhere:c"):
        await async_redis.set(key, "1")
    with patch.object(shared_runtime_bag, "get_async_redis_client", AsyncMock(return_value=async_redis)):
        keys = await shared_runtime_bag.SharedRuntimeBag("ns", int).keys()

    assert sorted(keys) == ["a", "b"]


@pytest.mark.asyncio
async def test_password_attempts_are_counted_with_their_expiry_in_one_pipeline(async_redis):
    from user_management.middleware import rate_limit

    limiter = rate_limit.TargetedPasswordChangeRateLimiter()
    async_redis.incr = _refuse  # only the pipeline may count
    target, actor = "target", "actor"
    keys = limiter._keys(target, actor)
    with patch.object(rate_limit, "get_async_redis_client", AsyncMock(return_value=async_redis)):
        await limiter.record_attempt(target, success=False, actor_id=actor)
        assert [await async_redis.get(key) for key in keys] == ["1", "1"]
        assert all([0 < await async_redis.ttl(key) <= limiter.WINDOW_SECONDS for key in keys])
        await limiter.record_attempt(target, success=True, actor_id=actor)

    assert await async_redis.exists(*keys) == 0
