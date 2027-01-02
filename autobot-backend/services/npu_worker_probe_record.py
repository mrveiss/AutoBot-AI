# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the pulse probe found about a worker, kept apart from what its health check says, and who probes (#24441).

Per worker, shared by every backend process and kept over a restart:

- ``npu:worker:{id}:probe``, a hash: ``failures`` (the run of failed probes), and ``state`` and ``message`` once that
  run marks the worker. Only a failed probe writes it, in one script, so it lapses a few intervals after the last
  probe that judged the worker.
- ``npu:worker:{id}:probe_note``: why the last probe could not judge the worker. It has its own lifetime, so it
  never lengthens the record's.
- ``npu:worker:{id}:probe_turn``: the lease of the one process that probes the worker (``LeaderLease``).

``npu_worker_status.combined_status`` reads the first two.
"""

from typing import Any, Mapping

from autobot_shared.leader_lease import LeaderLease, worker_identity
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

#: The record and the note live this many probe intervals past their last write.
_INTERVALS_KEPT = 3
#: A turn is kept this many of the longest waits between two probes.
_TURN_WAITS = 2

# Counts a failure and gives the count its state in one step. KEYS: record, note. ARGV: failures for the first state,
# failures for the second, the two states, the message before and after the count, the record's lifetime in seconds.
_COUNT_FAILURE_LUA = """
local count = redis.call('HINCRBY', KEYS[1], 'failures', 1)
redis.call('DEL', KEYS[2])
local state = ''
if count >= tonumber(ARGV[2]) then state = ARGV[4] elseif count >= tonumber(ARGV[1]) then state = ARGV[3] end
if state ~= '' then
    redis.call('HSET', KEYS[1], 'state', state, 'message', ARGV[5] .. count .. ARGV[6])
end
redis.call('EXPIRE', KEYS[1], ARGV[7])
return state
"""


def _key(worker_id: str) -> str:
    return f"npu:worker:{worker_id}:probe"


def _note_key(worker_id: str) -> str:
    return f"npu:worker:{worker_id}:probe_note"


def probe_record_ttl(defaults: Mapping[str, Any]) -> int:
    """Seconds the record lives, from the probe's own interval (``npu_pulse_canaries.yaml``)."""
    return int(_INTERVALS_KEPT * float(defaults.get("pulse_interval_seconds", 300)))


async def read_probe_record(redis: Any, worker_id: str) -> dict[str, str]:
    """The record with the note, empty when there is none or it cannot be read."""
    if not redis:
        return {}
    try:
        raw = await redis.hgetall(_key(worker_id))
        note = await redis.get(_note_key(worker_id))
    except Exception as e:
        logger.error("Failed to read the probe record of worker %s: %s", worker_id, e)
        return {}
    record = {}
    if isinstance(raw, dict):
        record = {decode_redis_value(field): decode_redis_value(value) for field, value in raw.items()}
    if isinstance(note, (bytes, str)):
        record["note"] = decode_redis_value(note)
    return record


async def add_probe_failure(redis: Any, worker_id: str, what: str, marks: tuple[int, str, int, str], ttl_s: int) -> str:
    """One more failure in the run; the state the run now gives the worker, or "".

    *what* holds ``{}`` where the count goes; *marks* is (failures, state) for the first and for the second state.
    """
    if not redis:
        return ""
    first_at, first_state, second_at, second_state = marks
    before, _, after = what.partition("{}")
    state = await redis.eval(
        _COUNT_FAILURE_LUA,
        2,
        _key(worker_id),
        _note_key(worker_id),
        first_at,
        second_at,
        first_state,
        second_state,
        before,
        after,
        ttl_s,
    )
    return decode_redis_value(state) or ""


async def note_not_probed(redis: Any, worker_id: str, why: str, ttl_s: int) -> None:
    """Why the probe could not judge the worker; the run of failures, its state and its lifetime stay."""
    if redis:
        await redis.set(_note_key(worker_id), f"Not probed: {why}", ex=ttl_s)


async def forget_probe_record(redis: Any, worker_id: str) -> None:
    """Drop the run of failures, its state and the note; a failure to do so is logged, the record then lapses."""
    if not redis:
        return
    try:
        await redis.delete(_key(worker_id), _note_key(worker_id))
    except Exception as e:
        logger.error("Failed to drop the probe record of worker %s: %s", worker_id, e)


def _turn_lease(redis: Any, worker_id: str, defaults: Mapping[str, Any]) -> LeaderLease:
    longest_wait = max(float(defaults.get("pulse_interval_seconds", 300)) * 1.2, 60)
    ttl_s = _TURN_WAITS * longest_wait + float(defaults.get("pulse_timeout_seconds", 30))

    async def _client(**_options: Any) -> Any:
        return redis

    return LeaderLease(
        f"npu:worker:{worker_id}:probe_turn",
        ttl_ms=int(ttl_s * 1000),
        worker_id=worker_identity(unique=True),
        label=f"NPU probe of worker {worker_id}",
        client_factory=_client,
    )


class ProbeTurns:
    """One probe for each worker and interval over all backend processes: each worker's lease has one holder."""

    def __init__(self) -> None:
        self._leases: dict[str, LeaderLease] = {}

    async def take(self, redis: Any, worker_id: str, defaults: Mapping[str, Any]) -> bool:
        """Whether this process probes the worker now. Without Redis there is nothing to share, so it does."""
        if not redis:
            return True
        if worker_id not in self._leases:
            self._leases[worker_id] = _turn_lease(redis, worker_id, defaults)
        # a Redis call that fails leaves a held turn held: the key still names this process, which could not retake it
        return await self._leases[worker_id].hold_or_refresh() is True

    async def release(self, worker_id: str | None = None) -> None:
        """Give up one worker's turn, or all of them."""
        for held in [worker_id] if worker_id else list(self._leases):
            lease = self._leases.pop(held, None)
            if lease:
                await lease.release()
