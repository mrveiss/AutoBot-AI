# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the pulse probe found about a worker, kept apart from what its health check says (#24441).

One Redis hash per worker, ``npu:worker:{id}:probe``, shared by every backend process and kept over a restart:
``failures`` (the run of failed probes), ``state`` and ``message`` (once that run marks the worker), and ``note``
(why the last probe could not judge it). Only the probe writes it; ``npu_worker_status.combined_status`` reads it.
It lapses when no probe has written it for a few intervals, so a probe that stops leaves no state behind for ever.
"""

from typing import Any, Mapping

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

#: The record lives this many probe intervals past the probe's last write.
_INTERVALS_KEPT = 3


def _key(worker_id: str) -> str:
    return f"npu:worker:{worker_id}:probe"


def probe_record_ttl(defaults: Mapping[str, Any]) -> int:
    """Seconds the record lives, from the probe's own interval (``npu_pulse_canaries.yaml``)."""
    return int(_INTERVALS_KEPT * float(defaults.get("pulse_interval_seconds", 300)))


async def read_probe_record(redis: Any, worker_id: str) -> dict[str, str]:
    """The record, empty when there is none or it cannot be read."""
    if not redis:
        return {}
    try:
        raw = await redis.hgetall(_key(worker_id))
    except Exception as e:
        logger.error("Failed to read the probe record of worker %s: %s", worker_id, e)
        return {}
    if not isinstance(raw, dict):
        return {}
    return {decode_redis_value(field): decode_redis_value(value) for field, value in raw.items()}


async def add_probe_failure(redis: Any, worker_id: str, ttl_s: int) -> int:
    """One more failure in the run; how many there are now (0 without a store to keep them)."""
    if not redis:
        return 0
    count = await redis.hincrby(_key(worker_id), "failures", 1)
    await redis.hdel(_key(worker_id), "note")
    await redis.expire(_key(worker_id), ttl_s)
    return int(count)


async def mark_probe_state(redis: Any, worker_id: str, state: str, message: str, ttl_s: int) -> None:
    """The state the run of failures gives the worker."""
    if redis:
        await redis.hset(_key(worker_id), mapping={"state": state, "message": message})
        await redis.expire(_key(worker_id), ttl_s)


async def note_not_probed(redis: Any, worker_id: str, why: str, ttl_s: int) -> None:
    """Why the probe could not judge the worker; the run of failures and its state stay."""
    if redis:
        await redis.hset(_key(worker_id), mapping={"note": f"Not probed: {why}"})
        await redis.expire(_key(worker_id), ttl_s)


async def forget_probe_record(redis: Any, worker_id: str) -> None:
    """Drop the run of failures, its state and the note; a failure to do so is logged, the record then lapses."""
    if not redis:
        return
    try:
        await redis.delete(_key(worker_id))
    except Exception as e:
        logger.error("Failed to drop the probe record of worker %s: %s", worker_id, e)
