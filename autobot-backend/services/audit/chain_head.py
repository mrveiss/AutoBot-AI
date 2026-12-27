# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit chain's published head and verification state, kept in Redis (#22005).

A hash chain cannot show that its last rows were deleted: the rows left still verify. So the head is
published here, outside the table the audit writer controls, and ``integrity.verify_chain`` compares
the table with it. Four keys under ``KEY_PREFIX``:

* ``head``: the high-water mark, the last head published. Sealed with the chain key.
* ``checkpoint``: the last row a clean verification reached. Sealed with the chain key, and compared
  like the mark, so losing one of the two does not lose the evidence of a cut tail.
* ``result``: the last verification report, so every process answers with the same one.
* ``state``: the counters and times behind the metrics, and ``generation``, which each failure raises.

A run reads all of it once, before it reads the table (:func:`read_published`), and every write names
what that read saw: a run that was overtaken cannot put an older head back, or store a clean result over
a failure or over a newer result. An unreachable Redis never raises from here; the caller is told the state is
``unavailable`` and says so in its report.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Awaitable, Callable, TypeVar

from redis.exceptions import RedisError, ResponseError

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

# ``Published.status``: what was found in place of the high-water mark.
FOUND = "found"
MISSING = "missing"
INVALID = "invalid"
UNAVAILABLE = "unavailable"

# What a clean run covered, as the label of the last-success time.
SCOPE_NEW_ROWS = "new_rows"
SCOPE_FULL = "full"

#: Breaks the mark carries. Past it the first one and the newest are kept; each is also in its failure event.
MAX_BREAKS = 20

_HEAD_FIELD = "head_seq"
_GENERATION_FIELD = "generation"
_STORED_AT_FIELD = "stored_at"
_LAST_OK_FIELD = "last_ok:"
_FAILED_FIELD = "failed:"

#: Set KEYS[1] to ARGV[2] only while it still holds ARGV[1] ('' = absent, or not a string at all).
_REPLACE_MARK = """
local current = redis.pcall('GET', KEYS[1])
if type(current) ~= 'string' then current = '' end
if current ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""
#: Set hash field ARGV[1] to ARGV[3] only while it still holds ARGV[2] ('' = absent).
_REPLACE_FIELD = """
if (redis.call('HGET', KEYS[1], ARGV[1]) or '') ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], ARGV[1], ARGV[3])
return 1
"""
#: Store a run (checkpoint ARGV[3], result ARGV[4]) only while the generation field ARGV[1] still holds ARGV[2],
#: so never over a failure recorded since the run began. ARGV[5] is the time of its reading and ARGV[6] the field
#: with that of the stored result: an older run leaves result and checkpoint alone. It still counts for its own
#: scope, so the time goes into the next ARGV[7] fields, where it never takes the place of a later one; the fields
#: after those are counters, each raised by one. A stored time that Redis's own clock has not reached came from a
#: worker whose clock was ahead: it is replaced, or the stale alert could not fire until that time had passed.
_STORE_VERIFIED = """
if (redis.call('HGET', KEYS[1], ARGV[1]) or '') ~= ARGV[2] then return 0 end
local when = tonumber(ARGV[5])
local now = tonumber(redis.call('TIME')[1]) + 1
local function before(field)
  local stored = tonumber(redis.call('HGET', KEYS[1], field) or '') or 0
  return stored <= when or stored > now
end
if before(ARGV[6]) then
  if ARGV[3] ~= '' then redis.call('SET', KEYS[2], ARGV[3]) end
  redis.call('SET', KEYS[3], ARGV[4])
  redis.call('HSET', KEYS[1], ARGV[6], ARGV[5])
end
for i = 8, #ARGV do
  if i <= 7 + tonumber(ARGV[7]) then
    if before(ARGV[i]) then redis.call('HSET', KEYS[1], ARGV[i], ARGV[5]) end
  else
    redis.call('HINCRBY', KEYS[1], ARGV[i], 1)
  end
end
return 1
"""


@dataclass(frozen=True)
class HeadMark:
    """A chained row, named by position and hash."""

    seq: int
    hash: str
    #: When a lost or unreadable mark was made again from the table.
    rebuilt_at: str | None = None
    #: The breaks found at the tail (``kind``, ``seq``, ``detail``, ``at``), oldest first; they stay on record.
    breaks: tuple[dict[str, Any], ...] = ()
    #: Set with a new break, and cleared once the audit log has the event that names it.
    event_due: bool = False

    @classmethod
    def from_body(cls, body: str) -> HeadMark:
        """The mark in a sealed JSON *body*."""
        fields = json.loads(body)
        return cls(**{**fields, "breaks": tuple(fields["breaks"])})


def kept_breaks(breaks: Iterable[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    """*breaks*, oldest first, down to ``MAX_BREAKS``: the first one and the newest."""
    every = tuple(breaks)
    return every if len(every) <= MAX_BREAKS else (every[0], *every[len(every) - MAX_BREAKS + 1 :])


@dataclass(frozen=True)
class Published:
    """Everything a run needs from Redis, read at one moment, with the raw values its writes are checked against."""

    status: str
    mark: HeadMark | None = None
    checkpoint: HeadMark | None = None
    mark_raw: bytes = b""
    live_head: bytes = b""
    generation: bytes = b""
    #: The breaks the audit log's own failure events name, read when there is no mark to say so.
    restored: tuple[dict[str, Any], ...] = ()

    @property
    def breaks(self) -> tuple[dict[str, Any], ...]:
        """Every break on record."""
        return self.mark.breaks if self.mark else self.restored


@dataclass
class ChainState:
    """What the metrics export: the live head as last seen, the last clean run per scope, failures by kind."""

    head_seq: int | None = None
    last_ok: dict[str, float] = field(default_factory=dict)
    failures: dict[str, int] = field(default_factory=dict)


async def _with_redis(operation: Callable[[Any], Awaitable[T]], default: T) -> T:
    """*operation* on a bytes client, or *default* (logged) when Redis cannot be used."""
    try:
        client = await get_async_redis_client(database="main", decode_responses=False)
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


def _opened(key: str, raw: bytes) -> HeadMark | None:
    """The mark in *raw*, or None when it is malformed or was not sealed with the chain key."""
    try:
        envelope = json.loads(raw)
        body = envelope["body"]
        if not audit_chain.same_digest(_seal_mac(key, body), envelope["mac"]):
            return None
        return HeadMark.from_body(body)
    except (ValueError, TypeError, KeyError):
        return None


def _bytes_or_empty(value: Any) -> bytes:
    """A pipeline reply as bytes; a key of the wrong type answers with an error, which reads as empty."""
    return value if isinstance(value, bytes) else b""


async def read_published() -> Published:
    """All of the published state. Read it BEFORE the table: a row committed in between must not look removed."""

    async def _read(client: Any) -> Published:
        pipe = client.pipeline(transaction=True)
        pipe.get(MARK_KEY)
        pipe.get(CHECKPOINT_KEY)
        pipe.hget(STATE_KEY, _HEAD_FIELD)
        pipe.hget(STATE_KEY, _GENERATION_FIELD)
        head, checkpoint, live, generation = await pipe.execute(raise_on_error=False)
        raw = _bytes_or_empty(head)
        mark = _opened(MARK_KEY, raw) if raw else None
        absent = not raw and not isinstance(head, ResponseError)
        return Published(
            status=FOUND if mark else MISSING if absent else INVALID,
            mark=mark,
            checkpoint=_opened(CHECKPOINT_KEY, _bytes_or_empty(checkpoint)),
            mark_raw=raw,
            live_head=_bytes_or_empty(live),
            generation=_bytes_or_empty(generation),
        )

    return await _with_redis(_read, Published(UNAVAILABLE))


async def replace_mark(published: Published, mark: HeadMark) -> bool:
    """Publish *mark* if the stored one is still the one *published* saw; whether it was published."""

    async def _replace(client: Any) -> bool:
        return bool(await client.eval(_REPLACE_MARK, 1, MARK_KEY, published.mark_raw, _sealed(MARK_KEY, mark)))

    return await _with_redis(_replace, False)


async def event_recorded(breaks: Iterable[dict[str, Any]]) -> None:
    """The audit log has an event naming *breaks*: a mark that carries no others needs none any more."""
    named = {(item["kind"], item["seq"]) for item in breaks}
    published = await read_published()
    mark = published.mark
    if mark and mark.event_due and named.issuperset((item["kind"], item["seq"]) for item in mark.breaks):
        await replace_mark(published, replace(mark, event_due=False))


async def record_live_head(published: Published, seq: int) -> None:
    """Store the head the table has now. It can go down, so a reader that was overtaken must not write its older one."""

    async def _replace(client: Any) -> None:
        await client.eval(_REPLACE_FIELD, 1, STATE_KEY, _HEAD_FIELD, published.live_head, seq)

    await _with_redis(_replace, None)


async def record_verified(
    published: Published,
    summary: dict[str, Any],
    checkpoint: HeadMark | None,
    when: float,
    scopes: Iterable[str] = (),
    kinds: Iterable[str] = (),
) -> bool:
    """Store a run that found nothing new, with the checkpoint it reached; False if a failure came first.

    When a run that began later is stored already, only the times and counters of this one are.

    A clean run gives the *scopes* whose last success it is, a run that repeats a break on record the
    *kinds* to count again.
    """
    sealed = _sealed(CHECKPOINT_KEY, checkpoint) if checkpoint else ""
    times = [_LAST_OK_FIELD + scope for scope in scopes]
    counters = [_FAILED_FIELD + kind for kind in sorted(kinds)]

    async def _store(client: Any) -> bool:
        keys = (STATE_KEY, CHECKPOINT_KEY, RESULT_KEY)
        stored = (sealed, json.dumps(summary), when, _STORED_AT_FIELD)
        args = (_GENERATION_FIELD, published.generation, *stored, len(times))
        return bool(await client.eval(_STORE_VERIFIED, len(keys), *keys, *args, *times, *counters))

    return await _with_redis(_store, False)


async def record_chain_failure(summary: dict[str, Any], kinds: Iterable[str]) -> bool:
    """Store a failed result, count each finding kind once, and drop the checkpoint: the next run is a full one.

    False when Redis did not take it; the caller's audit event then has the same effect on the next run.
    """

    async def _store(client: Any) -> bool:
        pipe = client.pipeline(transaction=True)
        pipe.hincrby(STATE_KEY, _GENERATION_FIELD, 1)
        pipe.set(RESULT_KEY, json.dumps(summary))
        pipe.delete(CHECKPOINT_KEY)
        for kind in sorted(kinds):
            pipe.hincrby(STATE_KEY, _FAILED_FIELD + kind, 1)
        await pipe.execute()
        return True

    return await _with_redis(_store, False)


async def stored_result() -> dict[str, Any] | None:
    """The last recorded report of any process, or None."""

    async def _get(client: Any) -> dict[str, Any] | None:
        raw = await client.get(RESULT_KEY)
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            logger.warning("audit chain: the stored result is not readable")
            return None

    return await _with_redis(_get, None)


async def read_state() -> ChainState | None:
    """The metric values; None when Redis cannot be read. Every known failure kind is present, at 0 if never seen."""

    async def _get(client: Any) -> ChainState:
        stored = {decode_redis_value(k): decode_redis_value(v) for k, v in (await client.hgetall(STATE_KEY)).items()}
        head = stored.get(_HEAD_FIELD)
        times = {scope: stored.get(_LAST_OK_FIELD + scope) for scope in (SCOPE_NEW_ROWS, SCOPE_FULL)}
        return ChainState(
            head_seq=int(head) if head else None,
            last_ok={scope: float(when) for scope, when in times.items() if when},
            failures={kind: int(stored.get(_FAILED_FIELD + kind) or 0) for kind in audit_chain.FINDING_KINDS},
        )

    return await _with_redis(_get, None)
