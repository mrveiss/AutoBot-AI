# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Routing an approval to a human who is not at the screen (#14068).

PR 2 of 2. The correlation half is ``services/remote_approval``; this decides
*where* the question is asked and delivers it.

The separation this module exists to preserve
---------------------------------------------
``remote`` changes **where the human is contacted**. It does not change **what
the agent may do**. The autonomy ceiling stays entirely with
``agent_loop/guard_profile`` and its ``require_approval_for_sensitive`` field.

That is the whole point of #14068. Today an operator stepping away has two
options: leave approvals on and let the run block until
``approval_timeout_seconds`` expires, or drop to the ``minimal`` guard profile
and remove the gate. The second is the one people actually take, so "nobody is
watching" silently becomes "the agent may do more" — the exact conflation this
separates. A future edit that lets this flag widen permissions has reproduced
the bug, and there is a test asserting every guard-profile field is byte
identical with the flag on and off.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Optional, Protocol

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.ssot_constants import TimingConstants
from services.remote_approval import DeliveredApproval, RemoteApprovalStore, _decoded, embed_token
from services.remote_target_verification import TargetVerdict, target_verdict

logger = get_logger(__name__)

_REMOTE_FLAG_KEY_PREFIX = "approval:remote:"

#: How long a session stays flagged remote without being refreshed.
REMOTE_FLAG_TTL_SECONDS = env_int("AUTOBOT_REMOTE_APPROVAL_FLAG_TTL_SECONDS", 604800)


#: Replace the hash with a revoked tombstone, but only while it still holds the bound secret, version and senders
#: that were checked. One script, so a registration made between the check and the swap is not touched. The
#: tombstone keeps the hash's remaining life (or ARGV[5] seconds if it had none) and has no target, so a session
#: whose backing was lost stays "revoked" (no remote answerer, no fall-back to a wider list) until its owner
#: registers again or clears it. When the tombstone expires the session reads as never registered, exactly as an
#: unrevoked registration does at the end of its life, so the configured approver list applies again from then.
#: A missing key is never tombstoned, whatever the arguments.
_REVOKE_IF_UNCHANGED_LUA = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
local v = redis.call('HMGET', KEYS[1], 'bound_secret_id', 'bound_version', 'allowed_senders')
if (v[1] or '') == ARGV[1] and (v[2] or '') == ARGV[2] and (v[3] or '') == ARGV[3] then
  local ttl = redis.call('PTTL', KEYS[1])
  redis.call('DEL', KEYS[1])
  if ttl == 0 then return 1 end
  redis.call('HSET', KEYS[1], 'revoked', ARGV[4])
  if ttl > 0 then
    redis.call('PEXPIRE', KEYS[1], ttl)
  else
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[5]))
  end
  return 1
end
return 0
"""
_REVOKED_REASON = "backing_lost"
_REVOKED_FIELD = "revoked"


class ApprovalSender(Protocol):
    """Sends one already-composed approval message to a channel.

    Deliberately narrow: this module must not know how any platform sends. The
    Gateway's egress seam and each live adapter already do, and #14270 put the
    governance there.
    """

    async def __call__(self, *, platform: str, channel_id: str, body: str) -> bool: ...


SLACK_PLATFORM = "slack"


@dataclass(frozen=True)
class RemoteTarget:
    """Where a given session's approvals should be asked, and who may answer."""

    platform: str
    #: A Gateway session id for a Gateway-delivered platform; empty for Slack, whose delivery is ``slack_hook``'s own
    #: approvals channel (#23307). A stored Slack target that still carries one is read as-is and the value is ignored.
    channel_id: str = ""
    #: Sender ids allowed to decide this session's approvals (#14068). Empty is
    #: a target nobody may answer from — see ``DeliveredApproval``.
    allowed_senders: tuple[str, ...] = ()
    #: The stored secret ``allowed_senders`` was verified from (#23307). Empty for a target nothing was verified
    #: from. While set, the target holds only as long as that secret exists, is still its owner's and is unrotated.
    bound_secret_id: str = ""
    bound_owner_id: str = ""
    bound_version: str = ""


@dataclass(frozen=True)
class TargetState:
    """A session's remote target when it holds, else None, with the verdict that explains the None."""

    target: Optional[RemoteTarget]
    verdict: TargetVerdict


class RemoteApprovalRouting:
    """Per-session 'the human is elsewhere' flag.

    Storage mirrors the flag's meaning: it is session state, not policy, so it
    lives in Redis beside other session flags rather than in the guard config.
    """

    async def set_remote(self, session_id: str, target: Optional[RemoteTarget]) -> bool:
        """Route this session's approvals to *target*, or clear with ``None``."""
        redis = await get_async_redis_client()
        if redis is None:
            logger.warning("Redis unavailable — cannot change remote routing for %s", session_id)
            return False
        key = f"{_REMOTE_FLAG_KEY_PREFIX}{session_id}"
        try:
            if target is None:
                await redis.delete(key)
                return True
            # One MULTI/EXEC: a reader never sees the key between the delete and the write (it would read as
            # "nothing registered"), a tombstone never survives a fresh registration, and the key never exists
            # without its expiry.
            async with redis.pipeline(transaction=True) as pipe:
                pipe.delete(key)
                pipe.hset(key, mapping=_registration_mapping(target))
                pipe.expire(key, REMOTE_FLAG_TTL_SECONDS)
                await pipe.execute()
            return True
        except Exception as exc:  # noqa: BLE001 - a routing change is not worth crashing a turn
            logger.error("Failed to set remote routing for %s: %s", session_id, exc)
            return False

    async def target_state(self, session_id: str) -> TargetState:
        """The session's target and whether it still holds; the verdict says why there is none.

        ``ABSENT`` is the only "nothing registered". ``UNKNOWN`` (the store or the check could not be reached, or the
        stored hash is incomplete) and ``DROP`` (a definite loss, left as a revoked tombstone) carry no target, and a
        caller choosing a default must not treat them as ``ABSENT``: neither may widen who may answer.
        """
        try:
            redis = await get_async_redis_client()
            if redis is None:
                return TargetState(None, TargetVerdict.UNKNOWN)
            data = await redis.hgetall(f"{_REMOTE_FLAG_KEY_PREFIX}{session_id}")
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to read remote routing for %s: %s", session_id, type(exc).__name__)
            return TargetState(None, TargetVerdict.UNKNOWN)
        target, verdict = _classify_hash(data)
        if target is None:
            return TargetState(None, verdict)
        verdict = await target_verdict(target)
        if verdict is TargetVerdict.DROP:
            logger.warning("Remote routing for %s revoked: nothing backs its allowed senders any more", session_id)
            await _revoke_if_unchanged(redis, session_id, target)
        return TargetState(target if verdict is TargetVerdict.HOLDS else None, verdict)

    async def target_for(self, session_id: str) -> Optional[RemoteTarget]:
        """Where *session_id*'s approvals go, or None to ask inline as today.

        None on any failure. An unreachable routing store must leave the
        approval on the screen it would already have used, never suppress it.
        A target that is revoked (``DROP``) or cannot be confirmed right now (``UNKNOWN``) also returns None,
        deliberately: ``deliver_approval`` then asks inline, and a caller that must tell those apart from "nothing
        registered" uses :meth:`target_state`.
        """
        return (await self.target_state(session_id)).target


async def _revoke_if_unchanged(redis, session_id: str, target: RemoteTarget) -> None:
    """Tombstone the target only while it is still the one that was checked, so a newer registration survives."""
    try:
        await redis.eval(
            _REVOKE_IF_UNCHANGED_LUA,
            1,
            f"{_REMOTE_FLAG_KEY_PREFIX}{session_id}",
            target.bound_secret_id,
            target.bound_version,
            ",".join(target.allowed_senders),
            _REVOKED_REASON,
            REMOTE_FLAG_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - the call is already refused; a later use revokes it again
        logger.error("Could not revoke remote routing for %s: %s", session_id, type(exc).__name__)


def _registration_mapping(target: RemoteTarget) -> dict:
    """The hash fields one registration writes."""
    return {
        "platform": target.platform,
        "channel_id": target.channel_id,
        "allowed_senders": ",".join(sid for sid in target.allowed_senders if sid),
        "bound_secret_id": target.bound_secret_id,
        "bound_owner_id": target.bound_owner_id,
        "bound_version": target.bound_version,
    }


def _classify_hash(data: dict) -> tuple[Optional[RemoteTarget], TargetVerdict]:
    """A stored hash as (target, verdict): empty is ABSENT, a tombstone DROP, an incomplete one UNKNOWN."""
    if not data:
        return None, TargetVerdict.ABSENT
    if _decoded(data, _REVOKED_FIELD):
        return None, TargetVerdict.DROP
    target = _target_from_hash(data)
    if target is None:
        logger.error("A stored remote routing hash is incomplete - treated as unverified, not as absent")
        return None, TargetVerdict.UNKNOWN
    return target, TargetVerdict.HOLDS


def _is_fully_bound(data: dict) -> bool:
    """A binding names its secret, the secret's owner and the verified version; any one missing is a partial record."""
    return all(_decoded(data, field) for field in ("bound_secret_id", "bound_owner_id", "bound_version"))


def _target_from_hash(data: dict) -> Optional[RemoteTarget]:
    platform = _decoded(data, "platform")
    channel_id = _decoded(data, "channel_id")
    if not platform:
        return None
    if not channel_id and not (platform == SLACK_PLATFORM and _is_fully_bound(data)):
        # Only a Slack target bound to a verified secret may carry no channel: its delivery does not use one.
        return None
    return RemoteTarget(
        platform=platform,
        channel_id=channel_id,
        allowed_senders=tuple(part for part in _decoded(data, "allowed_senders").split(",") if part),
        bound_secret_id=_decoded(data, "bound_secret_id"),
        bound_owner_id=_decoded(data, "bound_owner_id"),
        bound_version=_decoded(data, "bound_version"),
    )


async def deliver_approval(
    *,
    session_id: str,
    approval_id: str,
    body: str,
    send: ApprovalSender,
    routing: Optional[RemoteApprovalRouting] = None,
    store: Optional[RemoteApprovalStore] = None,
) -> bool:
    """Ask *session_id*'s human for a decision, wherever they are.

    Returns True only when the message was sent **and** the correlation was
    recorded. Both matter: an approval delivered without a recorded correlation
    is one whose reply can never resolve it, so the human answers into a void.
    The correlation is therefore written **before** the send — a recorded
    delivery that never went out costs one stale Redis key, while a send whose
    correlation failed to persist costs the operator's answer.

    Returns False when the session is not routed remotely; the caller then asks
    inline exactly as it does today. This function never decides *whether*
    approval is required — only where the question goes.
    """
    target = await (routing or RemoteApprovalRouting()).target_for(session_id)
    if target is None:
        return False
    if target.platform == SLACK_PLATFORM:
        # Slack approvals are posted by ``agent_loop.slack_hook`` to its own approvals channel; the Gateway has no
        # Slack channel to session lookup. No send, no correlation: the in-app gate decides here (#23307).
        logger.debug("Gateway mirror skipped for %s: Slack delivery belongs to the Slack hook", session_id)
        return False

    delivery_store = store or RemoteApprovalStore()
    recorded = await delivery_store.record_delivery(
        DeliveredApproval(
            approval_id=approval_id,
            platform=target.platform,
            channel_id=target.channel_id,
            allowed_senders=target.allowed_senders,
        )
    )
    if not recorded:
        logger.warning("Not delivering approval %s: correlation could not be recorded", approval_id)
        return False

    # #14068 review: the send is bounded. `WebSocketAdapter.send_message()` awaits
    # `websocket.send_json()` with no application-level timeout, so a peer that accepts the
    # connection and never drains left this await pending for ever. The caller mirrors
    # *before* starting its in-app approval polling, so an unbounded send here does not
    # merely lose the mirror -- it stops the in-app gate reaching its own timeout, and the
    # fail-closed denial that gate exists to produce never happens. A timeout is treated as
    # any other delivery failure: forget the correlation and return False, which is the
    # ordinary "answer it in-app" path.
    try:
        sent = await asyncio.wait_for(
            send(platform=target.platform, channel_id=target.channel_id, body=embed_token(body, approval_id)),
            timeout=TimingConstants.SHORT_TIMEOUT,
        )
    except asyncio.TimeoutError:
        logger.error(
            "Approval %s timed out after %ss being delivered to %s — forgetting the correlation so "
            "the in-app gate decides",
            approval_id,
            TimingConstants.SHORT_TIMEOUT,
            target.platform,
        )
        await delivery_store.forget(approval_id)
        return False
    except Exception as exc:  # noqa: BLE001 - a channel failure must not kill the run
        logger.error("Failed to deliver approval %s to %s: %s", approval_id, target.platform, exc)
        await delivery_store.forget(approval_id)
        return False

    if not sent:
        await delivery_store.forget(approval_id)
        return False
    return True


__all__ = [
    "ApprovalSender",
    "RemoteApprovalRouting",
    "RemoteTarget",
    "REMOTE_FLAG_TTL_SECONDS",
    "deliver_approval",
]
