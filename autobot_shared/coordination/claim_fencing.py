# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fenced claims: the part of the claim registry for a claim that guards another writer's data (#23236).

``work_claims`` answers who holds a scope. Some claims must also fence writes: a run whose claim
lapsed has to be told apart from a run that a later holder superseded, and a write must not land
after a takeover. A :class:`FencedClaims` family gives that. It differs from ``work_claims`` in:

* **Placement.** A family names its Redis database, the one its writer uses, because one Lua script
  can only check ownership and write inside one database. The caller passes the client.
* **Last-owner record.** Written in the same script as the claim, and kept long after the claim.
* **Revive.** A lapsed claim is taken again only while the last-owner record still names the caller.
* **Guarded write.** The ownership check and the write are one script.
* **In-flight writes.** A write that Redis cannot guard is marked; the scope is not claimed again
  while a mark is live.
* **Holderless mark.** A short create-if-absent lock for one decision, owned by a random token.

A scope here is an opaque string and a holder is one non-empty id. There is no subtree overlap.
Redis errors propagate: what an outage means is the caller's decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from autobot_shared.coordination.work_claims import require_holder
from autobot_shared.redis_utils import decode_redis_value, delete_if_value

# KEYS = claim, last owner, in-flight writes; ARGV = holder, claim TTL, last-owner TTL. The claim and its last owner
# are one script, so a claimer that pauses between them cannot overwrite a later owner's record (#22435). The claim
# is also refused while a former holder still has a marked write in flight (``mark_inflight``): that write was
# registered atomically with its owner check, so it cannot land beside the new owner's.
# 1 = claimed, 0 = held by another, -1 = free but a former holder's write is still in flight.
_ACQUIRE_FENCED_LUA = """
if redis.call('exists', KEYS[1]) == 1 then return 0 end
local t = redis.call('time')
redis.call('zremrangebyscore', KEYS[3], '-inf', t[1] * 1000 + math.floor(t[2] / 1000))
if redis.call('zcard', KEYS[3]) > 0 then return -1 end
redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('set', KEYS[2], ARGV[1], 'EX', ARGV[3])
return 1
"""
# KEYS = claim, last owner; ARGV = holder, claim TTL, last-owner TTL. 1 = renewed, 2 = lapsed and taken again (its
# own last-owner record is still there: nobody claimed it since), 0 = another holds it or held it since, or the
# record is gone: this holder is superseded and is never revived.
_REVIVE_LUA = """
local holder = redis.call('get', KEYS[1])
if holder == ARGV[1] then
  redis.call('expire', KEYS[1], ARGV[2])
  redis.call('set', KEYS[2], ARGV[1], 'EX', ARGV[3])
  return 1
end
if holder then return 0 end
if redis.call('get', KEYS[2]) ~= ARGV[1] then return 0 end
redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('set', KEYS[2], ARGV[1], 'EX', ARGV[3])
return 2
"""
# The write boundary's check as a script prefix (KEYS = claim, last owner; ARGV[1] = holder): a body appended to it
# runs only while this holder owns the scope, atomically with the check; false (nil) = not the owner. The body
# reads its own keys as K[i] and arguments as A[i].
OWNER_GUARD_LUA = """
local holder = redis.call('get', KEYS[1])
if holder then
  if holder ~= ARGV[1] then return false end
elseif redis.call('get', KEYS[2]) ~= ARGV[1] then return false end
local K, A = {unpack(KEYS, 3)}, {unpack(ARGV, 2)}
"""
_UNGUARDED_LUA = "local K, A = KEYS, ARGV\n"
# K = the scope's in-flight set; A = member, TTL in ms. Scores are expiry times on Redis's own clock, so workers
# need no shared clock. The set's own lifetime is only ever extended: a shorter mark must not end a longer one.
_MARK_BODY = """
local t = redis.call('time')
redis.call('zadd', K[1], t[1] * 1000 + math.floor(t[2] / 1000) + A[2], A[1])
if redis.call('pttl', K[1]) < tonumber(A[2]) then redis.call('pexpire', K[1], A[2]) end
return 1
"""


@dataclass(frozen=True)
class FencedClaims:
    """One family of fenced claims: the database its writer uses and its key prefixes."""

    database: str
    claim_prefix: str
    last_owner_prefix: str
    inflight_prefix: str
    mark_prefix: str

    def owner_keys(self, scope: str) -> list[str]:
        """The two keys ``OWNER_GUARD_LUA`` reads: the claim and the last-owner record."""
        return [f"{self.claim_prefix}{scope}", f"{self.last_owner_prefix}{scope}"]

    def inflight_key(self, scope: str) -> str:
        """The sorted set holding the marks of the scope's in-flight writes."""
        return f"{self.inflight_prefix}{scope}"

    def mark_key(self, scope: str) -> str:
        return f"{self.mark_prefix}{scope}"


def _require_ttls(ttl_s: int, last_ttl_s: int) -> None:
    """Refuse lifetimes that would fail a script part-way: Redis does not undo the writes made before."""
    if ttl_s < 1 or last_ttl_s < ttl_s:
        raise ValueError(f"need 1 <= ttl_s <= last_ttl_s; got ttl_s={ttl_s}, last_ttl_s={last_ttl_s}")


async def acquire_fenced(
    redis: Any, family: FencedClaims, scope: str, holder: str, *, ttl_s: int, last_ttl_s: int
) -> int:
    """Claim *scope* and record *holder* as its last owner, in one script.

    1 = claimed, 0 = held, -1 = free but a former holder's write is in flight.
    """
    require_holder(family.claim_prefix, holder)
    _require_ttls(ttl_s, last_ttl_s)
    keys = (*family.owner_keys(scope), family.inflight_key(scope))
    return await redis.eval(_ACQUIRE_FENCED_LUA, len(keys), *keys, holder, ttl_s, last_ttl_s)


async def renew_or_revive(
    redis: Any, family: FencedClaims, scope: str, holder: str, *, ttl_s: int, last_ttl_s: int
) -> int:
    """Extend a held claim, or take a lapsed one again if nobody claimed since. 1 renewed, 2 revived, 0 superseded."""
    _require_ttls(ttl_s, last_ttl_s)
    return await redis.eval(_REVIVE_LUA, 2, *family.owner_keys(scope), holder, ttl_s, last_ttl_s)


async def owns(redis: Any, family: FencedClaims, scope: str, holder: str) -> bool:
    """Whether *holder* holds the claim, or it lapsed and *holder* is still its last owner. Read-only."""
    if not isinstance(holder, str) or not holder.strip():
        return False  # no claim and no record read as None, which must not match a holder of None
    claim, last_owner = family.owner_keys(scope)
    current = decode_redis_value(await redis.get(claim))
    if current is not None:
        return current == holder
    return decode_redis_value(await redis.get(last_owner)) == holder


async def release_fenced(redis: Any, family: FencedClaims, scope: str, holder: str) -> bool:
    """Delete the claim only while *holder* holds it: a late release must not free a newer claim."""
    return await delete_if_value(redis, family.owner_keys(scope)[0], holder)


def guarded_call(family: FencedClaims, scope: str, holder: str, body: str, keys: list, args: list) -> tuple:
    """``eval`` arguments that run *body* only while *holder* owns *scope*; the script answers nil otherwise.

    *keys* must live in the family's database. Works for an async and a blocking client alike.
    """
    claim_keys = family.owner_keys(scope)
    return (OWNER_GUARD_LUA + body, len(claim_keys) + len(keys), *claim_keys, *keys, holder, *args)


def unguarded_call(body: str, keys: list, args: list) -> tuple:
    """``eval`` arguments that run the same *body* with no ownership check, for a writer that holds no claim."""
    return (_UNGUARDED_LUA + body, len(keys), *keys, *args)


async def mark_inflight(redis: Any, family: FencedClaims, scope: str, holder: str, member: str, ttl_ms: int) -> Any:
    """Register one write as in flight, atomically with the ownership check. None = *holder* is not the owner."""
    return await redis.eval(
        *guarded_call(family, scope, holder, _MARK_BODY, [family.inflight_key(scope)], [member, ttl_ms])
    )


async def renew_inflight(redis: Any, family: FencedClaims, scope: str, member: str, ttl_ms: int) -> None:
    """Keep a mark live. No ownership check: the write is in flight whoever owns the claim."""
    await redis.eval(*unguarded_call(_MARK_BODY, [family.inflight_key(scope)], [member, ttl_ms]))


async def drop_inflight(redis: Any, family: FencedClaims, scope: str, member: str) -> None:
    await redis.zrem(family.inflight_key(scope), member)


async def try_mark(redis: Any, family: FencedClaims, scope: str, token: str, *, ttl_s: int) -> bool:
    """Take the scope's holderless mark under *token*; False while another token holds it.

    For one short decision that no agent or task owns. It expires by itself. The caller makes the
    token, so it can still release a mark that was stored when the reply was lost.
    """
    return bool(await redis.set(family.mark_key(scope), token, nx=True, ex=ttl_s))


async def release_mark(redis: Any, family: FencedClaims, scope: str, token: str) -> bool:
    """Clear the mark only while *token* still owns it."""
    return await delete_if_value(redis, family.mark_key(scope), token)
