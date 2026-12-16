# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Correlating an approval delivered to a chat channel with the reply (#14068).

An approval can only be answered by a human looking at the app. For a platform
that runs unattended loops that makes an approval nobody can answer a stall, and
the only workaround — lowering the guard profile — grants the agent *more*
autonomy when what was needed was a different way to reach the person.

This module is the correlation half: embed a token in the delivered message,
recognise it in a reply, and map it back to the pending approval. Delivery
itself and the per-session routing flag are the next change in the stack; this
one has no side effects beyond its own Redis keys.

Fail-closed throughout. An unparseable reply, an unknown token, or a reply with
no clear decision resolves **nothing** — silence is not consent, and neither is
a thumbs-up on a message we cannot tie to a request.

Not built on ``services/slack_approval_integration.py``: that store is keyed by
workflow node and named for one platform, and bending a node-shaped, Slack-named
record into a channel-agnostic approval correlation would consolidate by
contortion. Its Slack thread tracking is still the right thing for the Slack
adapter's ``thread_ts`` and is wired in the delivery change, not here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.security.redaction import safe_log_text
from services.approval_reply_parser import parse_reply

logger = get_logger(__name__)

#: Redis key prefix for a pending approval's delivery record.
_DELIVERY_KEY_PREFIX = "approval:delivery:"

#: How long a delivered approval stays correlatable. Beyond this the reply can
#: no longer be tied to a request, and fail-closed means it resolves nothing.
REMOTE_APPROVAL_TTL_SECONDS = env_int("AUTOBOT_REMOTE_APPROVAL_TTL_SECONDS", 86400)

#: How long the in-app approval gate waits for a decision before it denies (the
#: poll window in ``chat_workflow/tool_handler``). A remote reply arriving after
#: this answers a request that has already been decided, so the correlation must
#: not outlive it (#14677).
APPROVAL_LIFETIME_SECONDS = env_int("AUTOBOT_APPROVAL_POLL_MAX_WAIT_SECONDS", 3600)

#: How long after a poll starts a missing-from-history command is given up on
#: (the former ``max_wait_time - 3590`` in the in-app gate, which went negative
#: whenever the lifetime above was set below 3590).
APPROVAL_MISMATCH_GRACE_SECONDS = env_int("AUTOBOT_APPROVAL_MISMATCH_GRACE_SECONDS", 10)

#: The delivery record lives for the shorter of the two lifetimes.
_DELIVERY_TTL_SECONDS = min(REMOTE_APPROVAL_TTL_SECONDS, APPROVAL_LIFETIME_SECONDS)

#: The correlation token, embedded in the delivered message.
#: Deliberately narrow: the id charset is bounded so a token cannot be forged by
#: pasting arbitrary text, and the pattern cannot span lines.
_TOKEN_RE = re.compile(r"\[ab:([A-Za-z0-9][A-Za-z0-9._-]{0,63})\]")


def embed_token(body: str, approval_id: str) -> str:
    """Append the correlation token to *body*.

    The token is what makes a reply resolvable. A delivered message without one
    is undeliverable rather than best-effort: a human answering a message we
    cannot correlate would believe they had approved something.
    """
    if not approval_id or not _TOKEN_RE.fullmatch(f"[ab:{approval_id}]"):
        raise ValueError(f"approval id is not token-safe: {approval_id!r}")
    return f"{body}\n\n[ab:{approval_id}]"


def extract_token(text: str) -> Optional[str]:
    """The approval id referenced by *text*, or None.

    Returns None when the text carries more than one token: a reply quoting two
    approvals names no single decision, and guessing which one would resolve the
    wrong request.
    """
    if not isinstance(text, str):
        return None
    found = _TOKEN_RE.findall(text)
    if len(found) != 1:
        return None
    return found[0]


def parse_decision(text: str) -> Optional[bool]:
    """True to approve, False to deny, None when the reply decides nothing.

    Delegates to the order- and negation-aware reader (#17494): consent needs a
    reply made only of affirmative words, so "do not approve" denies and
    contradictions, double negatives, hedges and questions resolve nothing.
    """
    if not isinstance(text, str):
        return None
    return parse_reply(_TOKEN_RE.sub(" ", text))


@dataclass(frozen=True)
class DeliveredApproval:
    """Where a pending approval was sent, so a reply can be tied back to it."""

    approval_id: str
    platform: str
    channel_id: str
    #: Sender ids permitted to answer this approval, recorded at delivery time
    #: (#14068). Empty means nobody: an approval nobody is authorised to answer
    #: stays pending, which is the fail-closed reading. Posting into the right
    #: channel is not authorisation -- channels have more members than the
    #: operator, and a reply is a decision.
    allowed_senders: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolvedReply:
    """A reply that named exactly one known approval and one clear decision."""

    approval_id: str
    approved: bool
    platform: str
    channel_id: str
    #: Who decided. Always one of the delivery's ``allowed_senders`` (#14068).
    sender_id: str = ""


class RemoteApprovalStore:
    """Redis-backed record of which approvals were delivered where."""

    async def record_delivery(self, delivery: DeliveredApproval) -> bool:
        """Remember that *delivery* went out. False when Redis is unavailable."""
        try:
            redis = await get_async_redis_client()
            if redis is None:
                logger.warning("Redis unavailable — approval %s delivered uncorrelated", delivery.approval_id)
                return False
            await redis.hset(
                f"{_DELIVERY_KEY_PREFIX}{delivery.approval_id}",
                mapping={
                    "platform": delivery.platform,
                    "channel_id": delivery.channel_id,
                    "allowed_senders": _join_senders(delivery.allowed_senders),
                },
            )
            await redis.expire(f"{_DELIVERY_KEY_PREFIX}{delivery.approval_id}", _DELIVERY_TTL_SECONDS)
            return True
        except Exception as exc:  # noqa: BLE001 - a correlation we cannot store is not a crash
            logger.error("Failed to record approval delivery %s: %s", delivery.approval_id, exc)
            return False

    async def get_delivery(self, approval_id: str) -> Optional[DeliveredApproval]:
        """The recorded delivery for *approval_id*, or None if unknown/expired."""
        try:
            redis = await get_async_redis_client()
            if redis is None:
                return None
            data = await redis.hgetall(f"{_DELIVERY_KEY_PREFIX}{approval_id}")
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to read approval delivery %s: %s", approval_id, exc)
            return None
        if not data:
            return None
        platform = _decoded(data, "platform")
        channel_id = _decoded(data, "channel_id")
        if not platform or not channel_id:
            return None
        return DeliveredApproval(
            approval_id=approval_id,
            platform=platform,
            channel_id=channel_id,
            allowed_senders=_split_senders(_decoded(data, "allowed_senders")),
        )

    async def consume(self, approval_id: str) -> bool:
        """Atomically spend the correlation: True for exactly one caller (#14677).

        Redis ``DEL`` returns how many keys it removed, so of any number of
        concurrent or repeated replies only one sees ``1``. A replay, a second
        approver racing the first, or Redis being unavailable all see False and
        resolve nothing.
        """
        try:
            redis = await get_async_redis_client()
            if redis is None:
                return False
            return await redis.delete(f"{_DELIVERY_KEY_PREFIX}{approval_id}") == 1
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to consume approval delivery %s: %s", approval_id, exc)
            return False

    async def forget(self, approval_id: str) -> None:
        """Drop the correlation once the approval is resolved."""
        try:
            redis = await get_async_redis_client()
            if redis is None:
                return
            await redis.delete(f"{_DELIVERY_KEY_PREFIX}{approval_id}")
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to clear approval delivery %s: %s", approval_id, exc)


def _join_senders(senders: tuple[str, ...]) -> str:
    """The allowlist as one Redis hash field. ``,`` is not a sender-id char."""
    return ",".join(s for s in senders if s)


def _split_senders(raw: str) -> tuple[str, ...]:
    """Parse :func:`_join_senders` back. An unreadable field yields nobody."""
    return tuple(part for part in raw.split(",") if part)


def _decoded(mapping: dict, key: str) -> str:
    """Field from a Redis hash, tolerating bytes or str keys and values."""
    value = mapping.get(key)
    if value is None:
        value = mapping.get(key.encode("utf-8"))
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def _reply_is_authorised(delivery: DeliveredApproval, platform: str, channel_id: str, sender_id: str) -> bool:
    """Sender on the allowlist and reply on the channel the question went to.

    Channel ids are never logged (#14677): they identify a person or a private
    conversation, so only the platform names appear in the log line.
    """
    if not sender_id or sender_id not in delivery.allowed_senders:
        logger.warning(
            "Approval reply for %s from a sender outside the allowlist — ignored, request stays pending",
            delivery.approval_id,
        )
        return False
    if delivery.platform != platform or delivery.channel_id != channel_id:
        logger.warning(
            "Approval reply for %s arrived on %s but was delivered to %s — ignored",
            delivery.approval_id,
            safe_log_text(platform),
            safe_log_text(delivery.platform),
        )
        return False
    return True


async def resolve_from_reply(
    text: str,
    *,
    platform: str,
    channel_id: str,
    sender_id: str,
    store: Optional[RemoteApprovalStore] = None,
) -> Optional[ResolvedReply]:
    """Tie a channel reply back to a pending approval, or return None.

    Every rejection path is deliberate and silent-by-design at the caller:

    * no token, or more than one — nothing to resolve;
    * no clear decision, or a contradictory one — the human has not answered;
    * a token we never delivered, or one that expired — not ours to act on;
    * a reply arriving on a different platform or channel than the delivery —
      the reply must come back where the question was asked, or anyone able to
      post the token anywhere could answer for the operator;
    * a reply from a sender outside the delivery's allowlist (#14068) — the
      channel is where the question was asked, not who may answer it.

    ``sender_id`` is a required keyword rather than an optional one on purpose:
    an approval is a safety control, and a caller that has not established who
    is answering must fail to compile, not silently resolve.
    """
    approval_id = extract_token(text)
    if approval_id is None:
        return None

    decision = parse_decision(text)
    if decision is None:
        logger.info("Approval reply for %s carried no clear decision", approval_id)
        return None

    reply_store = store or RemoteApprovalStore()
    delivery = await reply_store.get_delivery(approval_id)
    if delivery is None:
        logger.info("Approval reply names unknown or expired approval %s", approval_id)
        return None
    if not _reply_is_authorised(delivery, platform, channel_id, sender_id):
        return None
    if not await reply_store.consume(approval_id):
        logger.warning("Approval reply for %s lost the race or replayed a spent token — ignored", approval_id)
        return None

    return ResolvedReply(
        approval_id=approval_id,
        approved=decision,
        platform=platform,
        channel_id=channel_id,
        sender_id=sender_id,
    )


__all__ = [
    "DeliveredApproval",
    "RemoteApprovalStore",
    "ResolvedReply",
    "APPROVAL_LIFETIME_SECONDS",
    "APPROVAL_MISMATCH_GRACE_SECONDS",
    "REMOTE_APPROVAL_TTL_SECONDS",
    "embed_token",
    "extract_token",
    "parse_decision",
    "resolve_from_reply",
]
