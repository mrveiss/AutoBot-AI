# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Live service-health probing and the snapshot other planes read (#22273).

``ServiceRegistry.check_all_services_health`` used to run only from the CLI, so every
service stayed UNKNOWN with ``last_check`` 0. The scheduled ``tasks.probe_service_health``
calls :func:`probe_and_store`: it probes through the registry, then writes one Redis hash entry
per service. ``services.self_model_producer`` reads the hash through
:func:`read_service_health_snapshot`; the worker's in-process registry is not visible to it.
"""

import json
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.status_enums import HealthStatus
from utils.celery_schedules import SERVICE_HEALTH_PROBE_INTERVAL_SECONDS
from utils.service_registry import get_service_registry

logger = get_logger(__name__)

#: Redis hash (service name -> JSON health record) holding the latest probe of every service.
SERVICE_HEALTH_SNAPSHOT_KEY = "autobot:service_health:snapshot"

#: A snapshot outlives a few missed probes, then expires, so a stopped prober reads as "no data".
_SNAPSHOT_TTL_INTERVALS = 5


def _failures(health: Any, stored: Dict[str, Any]) -> int:
    """Failed checks in a row, counted on from the *stored* record.

    Every worker process has its own registry, so a registry's own count covers only the runs it handled (#23691).
    """
    before = stored.get("failure_count", 0)
    if health.status is HealthStatus.CIRCUIT_OPEN:  # skipped: this run says nothing new
        return before
    return before + 1 if health.status is HealthStatus.UNHEALTHY else 0


def _record(health: Any, stored: Dict[str, Any]) -> str:
    """One service's health as the JSON stored in the snapshot, after the *stored* record of the run before."""
    return json.dumps(
        {
            "status": health.status.value,
            "last_check": health.last_check,
            "failure_count": _failures(health, stored),
            "response_time": health.response_time,
            "error": health.error,
        }
    )


def _records(report: Dict[str, Any], stored: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """The snapshot of *report*, whose failure counts go on from the *stored* one."""
    return {name: _record(health, stored.get(name, {})) for name, health in report.items()}


def _decoded(raw: Dict[Any, Any]) -> Dict[str, Dict[str, Any]]:
    """The snapshot hash as Redis answers it, by service name."""
    return {decode_redis_value(name): json.loads(decode_redis_value(value)) for name, value in raw.items()}


async def _publish_snapshot(redis_client: Any, report: Dict[str, Any]) -> Dict[str, str]:
    """Replace the snapshot hash with *report* and set its expiry in one MULTI/EXEC transaction; return the records.

    Delete-then-write makes the stored set exactly the probed set, so a service that left the
    registry drops out; the transaction means readers never see an empty or unexpiring hash.
    The hash is watched from the read of the failure counts on: when another run writes it in
    between, this one reads again, so neither failure is lost (#23691).
    """
    ttl = SERVICE_HEALTH_PROBE_INTERVAL_SECONDS * _SNAPSHOT_TTL_INTERVALS

    async def replace(pipe: Any) -> Dict[str, str]:
        records = _records(report, _decoded(await pipe.hgetall(SERVICE_HEALTH_SNAPSHOT_KEY)))
        pipe.multi()
        pipe.delete(SERVICE_HEALTH_SNAPSHOT_KEY)
        if records:  # an empty probe still clears the key: a stale snapshot must not outlive its services
            pipe.hset(SERVICE_HEALTH_SNAPSHOT_KEY, mapping=records)
            pipe.expire(SERVICE_HEALTH_SNAPSHOT_KEY, ttl)
        return records

    return await redis_client.transaction(replace, SERVICE_HEALTH_SNAPSHOT_KEY, value_from_callable=True)


async def probe_and_store() -> Dict[str, Dict[str, Any]]:
    """Probe every registered service, store the snapshot, and return it."""
    report = await get_service_registry().check_all_services_health()
    redis_client = await get_redis_client(async_client=True, database="main")
    records = _records(report, {}) if redis_client is None else await _publish_snapshot(redis_client, report)
    logger.info("Service health probe: %d services stored", len(records))
    return {name: json.loads(raw) for name, raw in records.items()}


async def read_service_health_snapshot() -> Dict[str, Dict[str, Any]]:
    """The last stored probe of every service; empty when nothing was probed recently."""
    redis_client = await get_redis_client(async_client=True, database="main")
    if redis_client is None:
        return {}
    return _decoded(await redis_client.hgetall(SERVICE_HEALTH_SNAPSHOT_KEY))
