# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The scheduled probe populates service health outside the CLI (#22273)."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

from autobot_shared.service_registry_core import ServiceHealth
from autobot_shared.status_enums import HealthStatus
from services import service_health_probe as probe


def _registry(report: dict) -> MagicMock:
    registry = MagicMock()
    registry.check_all_services_health = AsyncMock(return_value=report)
    return registry


class _SnapshotRedis:
    """A Redis that holds the snapshot hash and nothing else, with redis-py's ``transaction``."""

    def __init__(self) -> None:
        self.hash: dict = {}
        self.ttl: int | None = None
        self.before_exec = None  # what another client does between this one's read and its EXEC, once

    async def transaction(self, func, *watches, value_from_callable: bool = False):
        assert watches == (probe.SERVICE_HEALTH_SNAPSHOT_KEY,) and value_from_callable
        while True:
            pipe = _Pipe(self)
            value = await func(pipe)
            other, self.before_exec = self.before_exec, None
            if other is None:
                for command in pipe.queued:
                    command()
                return value
            await other()  # the watched key changed: redis-py runs the function again


class _Pipe:
    """The pipeline of one attempt: reads answer at once, writes wait for EXEC."""

    def __init__(self, redis: _SnapshotRedis) -> None:
        self.redis, self.queued, self.in_multi = redis, [], False

    def _queue(self, key: str, command) -> None:
        assert self.in_multi and key == probe.SERVICE_HEALTH_SNAPSHOT_KEY
        self.queued.append(command)

    async def hgetall(self, key: str) -> dict:
        assert not self.in_multi and key == probe.SERVICE_HEALTH_SNAPSHOT_KEY
        return {name.encode(): value.encode() for name, value in self.redis.hash.items()}

    def multi(self) -> None:
        self.in_multi = True

    def delete(self, key: str) -> None:
        def command() -> None:
            self.redis.hash, self.redis.ttl = {}, None

        self._queue(key, command)

    def hset(self, key: str, mapping: dict) -> None:
        self._queue(key, lambda: self.redis.hash.update(mapping))

    def expire(self, key: str, ttl: int) -> None:
        self._queue(key, lambda: setattr(self.redis, "ttl", ttl))


async def _probe(redis_client, report: dict) -> dict:
    """One scheduled run that finds *report*, against *redis_client*."""
    get_redis = AsyncMock(return_value=redis_client)
    with (
        patch.object(probe, "get_service_registry", return_value=_registry(report)),
        patch.object(probe, "get_redis_client", new=get_redis),
    ):
        stored = await probe.probe_and_store()
    get_redis.assert_awaited_once_with(async_client=True, database="main")
    return stored


def test_probe_stores_last_check_and_failure_count_per_service():
    report = {
        "backend": ServiceHealth(status=HealthStatus.HEALTHY, last_check=100.0, failure_count=0, response_time=0.1),
        "redis": ServiceHealth(status=HealthStatus.UNHEALTHY, last_check=101.0, failure_count=7, error="no connection"),
    }
    redis_client = _SnapshotRedis()
    redis_client.hash = {"left-the-registry": "{}"}

    snapshot = asyncio.run(_probe(redis_client, report))

    assert snapshot["redis"] == {
        "status": "unhealthy",
        "last_check": 101.0,
        "failure_count": 1,  # the first failure in the snapshot, whatever this process has counted
        "response_time": None,
        "error": "no connection",
    }
    assert {name: json.loads(value) for name, value in redis_client.hash.items()} == snapshot
    assert set(snapshot) == {"backend", "redis"} and redis_client.ttl > 0


def _frontend(status: HealthStatus, own_count: int = 0) -> dict:
    return {"frontend": ServiceHealth(status=status, last_check=1.0, failure_count=own_count)}


def test_the_failure_count_does_not_depend_on_which_process_ran_the_probe():
    """#23691: two pool children each count their own runs, so the stored count jumped between the two counters."""
    redis_client = _SnapshotRedis()
    runs = [
        (_frontend(HealthStatus.UNHEALTHY, 4), 1),  # child 1
        (_frontend(HealthStatus.UNHEALTHY, 1), 2),  # child 2
        (_frontend(HealthStatus.CIRCUIT_OPEN, 5), 2),  # child 1 skipped its check
        (_frontend(HealthStatus.UNHEALTHY, 2), 3),
        (_frontend(HealthStatus.HEALTHY), 0),
        (_frontend(HealthStatus.UNHEALTHY, 6), 1),
        (_frontend(HealthStatus.UNKNOWN), 0),
    ]
    for report, expected in runs:
        assert asyncio.run(_probe(redis_client, report))["frontend"]["failure_count"] == expected


def test_two_runs_at_once_lose_no_failure():
    redis_client = _SnapshotRedis()

    async def other_run() -> None:
        await probe._publish_snapshot(redis_client, _frontend(HealthStatus.UNHEALTHY))

    redis_client.before_exec = other_run
    assert asyncio.run(_probe(redis_client, _frontend(HealthStatus.UNHEALTHY)))["frontend"]["failure_count"] == 2


def test_an_empty_probe_still_clears_the_stored_snapshot():
    """Every service left the registry: the old snapshot must not keep answering for them."""
    redis_client = _SnapshotRedis()
    redis_client.hash = {"backend": "{}"}
    assert asyncio.run(_probe(redis_client, {})) == {}
    assert redis_client.hash == {} and redis_client.ttl is None


def test_without_a_redis_the_probe_still_answers():
    snapshot = asyncio.run(_probe(None, _frontend(HealthStatus.UNHEALTHY)))
    assert snapshot["frontend"]["failure_count"] == 1


def test_read_snapshot_decodes_bytes_and_text_replies():
    raw = {b"backend": b'{"status": "healthy", "failure_count": 0}', "redis": '{"status": "unhealthy"}'}
    redis_client = MagicMock(hgetall=AsyncMock(return_value=raw))
    get_redis = AsyncMock(return_value=redis_client)
    with patch.object(probe, "get_redis_client", new=get_redis):
        snapshot = asyncio.run(probe.read_service_health_snapshot())
    get_redis.assert_awaited_once_with(async_client=True, database="main")
    redis_client.hgetall.assert_awaited_once_with(probe.SERVICE_HEALTH_SNAPSHOT_KEY)
    assert snapshot == {"backend": {"status": "healthy", "failure_count": 0}, "redis": {"status": "unhealthy"}}


def test_probe_is_on_the_beat_schedule():
    """The schedule is read from celery_app.py's source: the conftest stubs celery_app (#22280)."""
    from tasks.service_health_probe_task import probe_service_health
    from testkit.beat_schedule import beat_schedule_entries

    assert probe_service_health.name == "tasks.probe_service_health"
    assert beat_schedule_entries()["service-health-probe"]["task"] == "tasks.probe_service_health"
