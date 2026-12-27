# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit chain's published head and verification state, kept in Redis (#22005).

A hash chain cannot show that its last rows were deleted: the rows left still verify. So the head is
published here, outside the table the audit writer controls, and ``integrity.verify_chain`` compares
the table with it. Four keys under ``KEY_PREFIX``:

* ``head``: the high-water mark, the highest head ever published. Sealed with the chain key.
* ``checkpoint``: the last row a clean verification reached. Sealed with the chain key.
* ``result``: the last verification report, so every process answers with the same one.
* ``state``: the counters and times the metrics are built from.

The mark and the checkpoint are written by compare-and-set against the value the caller read, so a
slower writer can never put an older one back. Redis trouble never raises from here: the caller is
told the state is unavailable and says so in its report.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable, TypeVar

from redis.exceptions import RedisError

from autobot_shared import audit_chain
from autobot_shared.audit_chain_writer import chain_key
from autobot_shared.env_utils import env_str
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

T = TypeVar("T")

#: Not under ``audit:``, which holds audit records only (#17225 D4).
KEY_PREFIX = env_str("AUTOBOT_AUDIT_CHAIN_KEY_PREFIX", "audit_chain")
MARK_KEY = f"{KEY_PREFIX}:head"
CHECKPOINT_KEY = f"{KEY_PREFIX}:checkpoint"
RESULT_KEY = f"{KEY_PREFIX}:result"
STATE_KEY = f"{KEY_PREFIX}:state"

# ``SealedRead.status``.
FOUND = "found"
MISSING = "missing"
INVALID = "invalid"
UNAVAILABLE = "unavailable"

_HEAD_FIELD = "head_seq"
_LAST_OK_FIELD = "last_ok"
_FAILED_FIELD = "failed:"

#: Set KEYS[1] to ARGV[2] only while it still holds ARGV[1] ('' = absent).
_COMPARE_AND_SET = """
if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""


@dataclass(frozen=True)
class HeadMark:
    """A chained row, named by position and hash; ``rebuilt_at`` when a lost mark was made again from the table."""

    seq: int
    hash: str
    rebuilt_at: str | None = None


@dataclass(frozen=True)
class SealedRead:
    """What a sealed key held: its status, the mark when it verified, and the raw value for compare-and-set."""

    status: str
    mark: HeadMark | None = None
    raw: str = ""


@dataclass
class ChainState:
    """What the metrics export: the live head as last seen, the last clean run, and failures by finding kind."""

    head_seq: int | None = None
    last_ok: float | None = None
    failures: dict[str, int] = field(default_factory=dict)


async def _with_redis(operation: Callable[[Any], Awaitable[T]], default: T) -> T:
    """*operation* on the client, or *default* (logged) when Redis cannot be used."""
    try:
        client = await get_async_redis_client(database="main")
        if client is not None:
            return await operation(client)
        logger.warning("audit chain: Redis unavailable, the published state was not used")
    except (RedisError, OSError, asyncio.TimeoutError) as exc:
        logger.warning("audit chain: Redis failed, the published state was not used: %s", type(exc).__name__)
    return default


def _seal_mac(key: str, body: str) -> str:
    """A MAC over the key name and the body, so a checkpoint cannot be passed off as the mark."""
    digest = hashlib.sha256(f"{key}\n{body}".encode("utf-8")).hexdigest()
    return audit_chain.row_mac(chain_key()[0], digest)


def _sealed(key: str, mark: HeadMark) -> str:
    body = json.dumps(asdict(mark), sort_keys=True)
    return json.dumps({"body": body, "mac": _seal_mac(key, body)})


def _opened(key: str, raw: str) -> HeadMark | None:
    """The mark in *raw*, or None when it is malformed or was not sealed with the chain key."""
    try:
        envelope = json.loads(raw)
        body = envelope["body"]
        if not audit_chain.same_digest(_seal_mac(key, body), envelope["mac"]):
            return None
        return HeadMark(**json.loads(body))
    except (ValueError, TypeError, KeyError):
        return None


async def _read_sealed(key: str) -> SealedRead:
    async def _get(client: Any) -> SealedRead:
        raw = decode_redis_value(await client.get(key))
        if not raw:
            return SealedRead(MISSING)
        mark = _opened(key, raw)
        return SealedRead(FOUND if mark else INVALID, mark, raw)

    return await _with_redis(_get, SealedRead(UNAVAILABLE))


async def _replace_sealed(key: str, expected: SealedRead, mark: HeadMark) -> bool:
    async def _set(client: Any) -> bool:
        return bool(await client.eval(_COMPARE_AND_SET, 1, key, expected.raw, _sealed(key, mark)))

    return await _with_redis(_set, False)


async def read_mark() -> SealedRead:
    """The high-water mark. Read it BEFORE the table: a row committed in between must not look removed."""
    return await _read_sealed(MARK_KEY)


async def replace_mark(expected: SealedRead, mark: HeadMark) -> bool:
    """Publish *mark* if the stored one is still *expected*; whether it was published."""
    return await _replace_sealed(MARK_KEY, expected, mark)


async def read_checkpoint() -> SealedRead:
    """The last row a clean verification reached."""
    return await _read_sealed(CHECKPOINT_KEY)


async def replace_checkpoint(expected: SealedRead, mark: HeadMark) -> bool:
    """Move the checkpoint to *mark* if it is still *expected*; False after a failure dropped it meanwhile."""
    return await _replace_sealed(CHECKPOINT_KEY, expected, mark)


async def record_success(summary: dict[str, Any], when: float) -> None:
    """Store a clean result and its time."""

    async def _write(client: Any) -> None:
        await client.set(RESULT_KEY, json.dumps(summary))
        await client.hset(STATE_KEY, _LAST_OK_FIELD, when)

    await _with_redis(_write, None)


async def record_failure(summary: dict[str, Any], kinds: set[str]) -> None:
    """Store a failed result, count each finding kind once, and drop the checkpoint: the next run is a full one."""

    async def _write(client: Any) -> None:
        await client.set(RESULT_KEY, json.dumps(summary))
        await client.delete(CHECKPOINT_KEY)
        for kind in sorted(kinds):
            await client.hincrby(STATE_KEY, _FAILED_FIELD + kind, 1)

    await _with_redis(_write, None)


async def record_live_head(seq: int) -> None:
    """Store the head the table has now, which unlike the mark can go down."""

    async def _write(client: Any) -> None:
        await client.hset(STATE_KEY, _HEAD_FIELD, seq)

    await _with_redis(_write, None)


async def stored_result() -> dict[str, Any] | None:
    """The last recorded report of any process, or None."""

    async def _get(client: Any) -> dict[str, Any] | None:
        raw = decode_redis_value(await client.get(RESULT_KEY))
        return json.loads(raw) if raw else None

    return await _with_redis(_get, None)


async def read_state() -> ChainState | None:
    """The metric values; None when Redis cannot be read. Every known failure kind is present, at 0 if never seen."""

    async def _get(client: Any) -> ChainState:
        stored = {decode_redis_value(k): decode_redis_value(v) for k, v in (await client.hgetall(STATE_KEY)).items()}
        head, last_ok = stored.get(_HEAD_FIELD), stored.get(_LAST_OK_FIELD)
        return ChainState(
            head_seq=int(head) if head else None,
            last_ok=float(last_ok) if last_ok else None,
            failures={kind: int(stored.get(_FAILED_FIELD + kind) or 0) for kind in audit_chain.FINDING_KINDS},
        )

    return await _with_redis(_get, None)
