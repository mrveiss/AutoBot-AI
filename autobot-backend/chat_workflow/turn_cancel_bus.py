# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deliver a turn cancel to whichever worker holds the turn (#18448).

``turn_control``'s registry is per process, and the backend can run several
workers, so a cancel landing on the wrong one used to answer "no turn" while the
model kept generating. Here a worker running a turn subscribes to a channel keyed
by the session id; a cancel is published on it and each subscriber runs the same
local teardown, then acks with how many turns it stopped.

The answer is honest: the requester asks through ``autobot_shared.worker_ask``, which
waits for as many acks as ``PUBLISH`` reached, and it reports ``confirmed=False`` when
the bus is unreachable or an ack does not arrive within
``AUTOBOT_CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS``. The local worker is cancelled
directly first, so a single-worker deployment never depends on Redis for a stop.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_subscription import close_subscription, subscription_messages
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.worker_ask import LISTENER_FIELD, ask_every_worker

logger = get_logger(__name__)

CHANNEL_PREFIX = "autobot:chat:turn-cancel:"
ACK_PREFIX = "autobot:chat:turn-cancel-ack:"

#: How long the requester waits for the workers that were listening to ack (#18448).
CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS: float = env_float_clamped(
    "AUTOBOT_CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS", default=5.0, positive_finite=True
)

#: This process's identity on the bus; a message it published itself is not re-run.
WORKER_ID: str = uuid.uuid4().hex

LocalCancel = Callable[..., Awaitable[int]]  # (session_id, reason, **scope)


@dataclass(frozen=True)
class CancelOutcome:
    """How many turns were stopped across workers, and whether every worker answered."""

    cancelled: int
    confirmed: bool


def _decode(raw: Any) -> dict:
    raw = decode_redis_value(raw)
    return json.loads(raw)


async def _serve(pubsub: Any, redis: Any, session_id: str, on_cancel: LocalCancel) -> None:
    """Handle cancels published for *session_id* until cancelled."""
    listener = uuid.uuid4().hex  # not the worker's id: two turns of one session can run here
    async for message in subscription_messages(pubsub):
        if message.get("type") != "message":
            continue
        try:
            request = _decode(message["data"])
            own = request["origin"] == WORKER_ID
            cancelled = 0 if own else await on_cancel(session_id, request["reason"], **(request.get("scope") or {}))
            ack = json.dumps({"worker": WORKER_ID, LISTENER_FIELD: listener, "cancelled": cancelled})
            await redis.publish(ACK_PREFIX + request["request_id"], ack)
        except Exception as exc:  # noqa: BLE001 - one bad message must not end the listener
            logger.warning("turn-cancel request for session %s failed: %s", session_id, exc)


@contextlib.asynccontextmanager
async def listening(session_id: str, on_cancel: LocalCancel) -> AsyncIterator[None]:
    """While a turn runs here, answer cancels published for its session.

    Failing to subscribe never fails the turn: it only means a cancel arriving at
    another worker cannot reach this one, which the requester reports as unconfirmed.
    """
    pubsub, task = None, None
    channel = CHANNEL_PREFIX + session_id
    try:
        async with asyncio.timeout(CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS):  # a hanging Redis must not hold the turn
            redis = await get_async_redis_client(database="main")
            if redis is not None:
                pubsub = redis.pubsub()
                await pubsub.subscribe(channel)
        if pubsub is not None:
            task = asyncio.create_task(_serve(pubsub, redis, session_id, on_cancel))
    except Exception as exc:  # noqa: BLE001
        logger.warning("turn-cancel bus unavailable for session %s: %s", session_id, exc)
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if pubsub is not None:
            await close_subscription(pubsub, "turn-cancel")


async def _publish_and_collect(session_id: str, reason: str, origin: str, scope: dict) -> tuple[int, bool]:
    replies = await ask_every_worker(
        await get_async_redis_client(database="main"),
        CHANNEL_PREFIX + session_id,
        ACK_PREFIX,
        {"origin": origin, "reason": reason, "scope": scope},
        read=lambda ack: int(ack["cancelled"]),
        timeout=CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS,
        what="turn-cancel",
    )
    # No listener is a confirmed nothing; no Redis is not.
    return sum(replies.answers), replies.all_answered


async def request_cancel(
    session_id: str, reason: str, local_cancel: LocalCancel, worker_id: str | None = None, scope: dict | None = None
) -> CancelOutcome:
    """Cancel *session_id*'s turn on this worker, then on every other worker holding one.

    *scope* narrows which turns each worker stops (``turn_control.cancel_turn``'s ``before`` and ``user``).
    """
    scope = scope or {}
    local = await local_cancel(session_id, reason, **scope)
    try:
        remote, confirmed = await _publish_and_collect(session_id, reason, worker_id or WORKER_ID, scope)
    except Exception as exc:  # noqa: BLE001
        logger.warning("turn-cancel bus failed for session %s: %s", session_id, exc)
        remote, confirmed = 0, False
    return CancelOutcome(cancelled=local + remote, confirmed=confirmed)
