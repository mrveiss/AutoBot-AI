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


def test_probe_stores_last_check_and_failure_count_per_service():
    report = {
        "backend": ServiceHealth(status=HealthStatus.HEALTHY, last_check=100.0, failure_count=0, response_time=0.1),
        "redis": ServiceHealth(status=HealthStatus.UNHEALTHY, last_check=101.0, failure_count=7, error="no connection"),
    }
    pipe = MagicMock(execute=AsyncMock())
    redis_client = MagicMock(pipeline=MagicMock(return_value=pipe), hgetall=AsyncMock(return_value={}))
    with (
        patch.object(probe, "get_service_registry", return_value=_registry(report)),
        patch.object(probe, "get_redis_client", new=AsyncMock(return_value=redis_client)),
    ):
        snapshot = asyncio.run(probe.probe_and_store())

    assert snapshot["redis"] == {
        "status": "unhealthy",
        "last_check": 101.0,
        "failure_count": 1,  # the first failure in the snapshot, whatever this process has counted
        "response_time": None,
        "error": "no connection",
    }
    redis_client.pipeline.assert_called_once_with(transaction=True)
    # Full replacement plus expiry in one MULTI/EXEC: delete, write, expire, then a single execute.
    pipe.delete.assert_called_once_with(probe.SERVICE_HEALTH_SNAPSHOT_KEY)
    stored = pipe.hset.call_args.kwargs["mapping"]
    assert json.loads(stored["backend"])["last_check"] == 100.0
    pipe.expire.assert_called_once()
    pipe.execute.assert_awaited_once()


class _StoredHashes:
    """A Redis that keeps the snapshot hash between runs."""

    def __init__(self) -> None:
        self.hash: dict = {}

    def pipeline(self, transaction: bool) -> "_StoredHashes":
        return self

    def delete(self, _key: str) -> None:
        self.hash = {}

    def hset(self, _key: str, mapping: dict) -> None:
        self.hash = dict(mapping)

    def expire(self, _key: str, _ttl: int) -> None: ...

    async def execute(self) -> None: ...

    async def hgetall(self, _key: str) -> dict:
        return self.hash


def test_the_failure_count_does_not_depend_on_which_process_ran_the_probe():
    """#23691: two pool children each count their own runs, so the stored count jumped between the two counters."""

    def seen(status: HealthStatus, own_count: int) -> MagicMock:
        return _registry({"frontend": ServiceHealth(status=status, last_check=1.0, failure_count=own_count)})

    runs = [
        (seen(HealthStatus.UNHEALTHY, 4), 1),  # child 1
        (seen(HealthStatus.UNHEALTHY, 1), 2),  # child 2
        (seen(HealthStatus.CIRCUIT_OPEN, 5), 2),  # child 1 skipped its check
        (seen(HealthStatus.UNHEALTHY, 2), 3),
        (seen(HealthStatus.HEALTHY, 0), 0),
        (seen(HealthStatus.UNHEALTHY, 6), 1),
        (seen(HealthStatus.UNKNOWN, 0), 0),
    ]
    with patch.object(probe, "get_redis_client", new=AsyncMock(return_value=_StoredHashes())):
        for registry, expected in runs:
            with patch.object(probe, "get_service_registry", return_value=registry):
                assert asyncio.run(probe.probe_and_store())["frontend"]["failure_count"] == expected


def test_an_empty_probe_still_clears_the_stored_snapshot():
    """Every service left the registry: the old snapshot must not keep answering for them."""
    pipe = MagicMock(execute=AsyncMock())
    redis_client = MagicMock(pipeline=MagicMock(return_value=pipe), hgetall=AsyncMock(return_value={}))
    with (
        patch.object(probe, "get_service_registry", return_value=_registry({})),
        patch.object(probe, "get_redis_client", new=AsyncMock(return_value=redis_client)),
    ):
        assert asyncio.run(probe.probe_and_store()) == {}
    pipe.delete.assert_called_once_with(probe.SERVICE_HEALTH_SNAPSHOT_KEY)
    pipe.hset.assert_not_called()
    pipe.execute.assert_awaited_once()


def test_read_snapshot_decodes_bytes_and_text_replies():
    raw = {b"backend": b'{"status": "healthy", "failure_count": 0}', "redis": '{"status": "unhealthy"}'}
    redis_client = MagicMock(hgetall=AsyncMock(return_value=raw))
    with patch.object(probe, "get_redis_client", new=AsyncMock(return_value=redis_client)):
        snapshot = asyncio.run(probe.read_service_health_snapshot())
    assert snapshot == {"backend": {"status": "healthy", "failure_count": 0}, "redis": {"status": "unhealthy"}}


def test_probe_is_on_the_beat_schedule():
    """The schedule is read from celery_app.py's source: the conftest stubs celery_app (#22280)."""
    from tasks.service_health_probe_task import probe_service_health
    from testkit.beat_schedule import beat_schedule_entries

    assert probe_service_health.name == "tasks.probe_service_health"
    assert beat_schedule_entries()["service-health-probe"]["task"] == "tasks.probe_service_health"
