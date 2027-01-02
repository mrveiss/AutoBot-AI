# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one way to wait for the messages of a Redis subscription (#24624).

``pubsub.listen()`` is not used: depending on the client version, a quiet channel either reads into the socket
timeout and is subscribed again, or waits without limit on a link that is gone. Here each wait has its own
limit. A quiet subscription is sent a PING; when nothing at all comes back, its connection is dropped, so the
next wait connects and subscribes again and the caller sees a further "subscribe" confirmation.

Every message is yielded, confirmations and "pong" answers included: the caller picks by ``type``.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_management.config import SOCKET_TIMEOUT_S

logger = get_logger(__name__)

#: How long one quiet stretch lasts: after one a PING is sent, after a second without an answer the link is dropped.
SUBSCRIPTION_WAIT_SECONDS: float = SOCKET_TIMEOUT_S

_SHORTEST_WAIT_SECONDS = 0.001

#: Reads in the last look: the client answers None for the reply to each of its own health checks as well, and
#: sends at most one per wait, so a received message can stand behind a few of them.
_LAST_LOOKS = 4

_NO_ANSWER = "A Redis subscription gave no answer to a PING; connecting again"


class _Quiet:
    """How long the subscription has been quiet, and whether a PING waits for an answer.

    Measured by the clock: the client also answers None early, for the reply to its own health check.
    """

    def __init__(self) -> None:
        self.heard()

    def heard(self) -> None:
        self._pinged = False
        self._until = time.monotonic() + SUBSCRIPTION_WAIT_SECONDS

    def wait_seconds(self) -> float:
        return max(self._until - time.monotonic(), _SHORTEST_WAIT_SECONDS)

    def ran_out(self) -> bool:
        return time.monotonic() >= self._until

    def next_stretch(self) -> bool:
        """Start the next quiet stretch; True when a PING was already waiting, so the link is to be dropped."""
        unanswered = self._pinged
        self.heard()
        self._pinged = not unanswered
        return unanswered


def _as_client_pong(message: dict) -> dict:
    """The answer to our PING in the client's own "pong" shape.

    Under RESP3 with ``decode_responses`` it arrives as the string "PONG", which the client takes apart into
    letters: type "P", channel "O", data "N".
    """
    if message.get("type") == "P" and message.get("channel") == "O" and message.get("data") == "N":
        return {"type": "pong", "pattern": None, "channel": None, "data": ""}
    return message


async def _after_quiet_stretch(pubsub: Any, quiet: _Quiet) -> dict | None:
    """Send a PING, or drop a link whose last one brought nothing; a message found by the last look is returned."""
    if not quiet.next_stretch():
        await pubsub.ping()
        return None
    for _ in range(_LAST_LOOKS):  # what a stalled process has not read yet
        message = await pubsub.get_message(timeout=0)
        if message is not None or not pubsub.subscribed:  # closed meanwhile: take no new connection
            return message
    logger.warning(_NO_ANSWER)
    await pubsub.connection.disconnect(nowait=True)  # do not wait on a link that is gone
    return None


def _after_quiet_stretch_sync(pubsub: Any, quiet: _Quiet) -> dict | None:
    """:func:`_after_quiet_stretch` for the synchronous client."""
    if not quiet.next_stretch():
        pubsub.ping()
        return None
    for _ in range(_LAST_LOOKS):
        message = pubsub.get_message(timeout=0)
        if message is not None or not pubsub.subscribed:
            return message
    logger.warning(_NO_ANSWER)
    pubsub.connection.disconnect()
    return None


async def subscription_messages(pubsub: Any, *, stopped: Callable[[], bool] | None = None) -> AsyncIterator[dict]:
    """Yield what *pubsub* (``redis.asyncio``) receives while it is subscribed and *stopped* says no."""
    quiet = _Quiet()
    while pubsub.subscribed and not (stopped is not None and stopped()):
        message = await pubsub.get_message(timeout=quiet.wait_seconds())
        if message is None and quiet.ran_out() and pubsub.subscribed:
            message = await _after_quiet_stretch(pubsub, quiet)
        if message is not None:
            yield _as_client_pong(message)
            quiet.heard()  # after the yield: the caller's own time is not silence


def subscription_messages_sync(pubsub: Any, *, stopped: Callable[[], bool] | None = None) -> Iterator[dict]:
    """:func:`subscription_messages` for the synchronous client; each step blocks its thread."""
    quiet = _Quiet()
    while pubsub.subscribed and not (stopped is not None and stopped()):
        message = pubsub.get_message(timeout=quiet.wait_seconds())
        if message is None and quiet.ran_out() and pubsub.subscribed:
            message = _after_quiet_stretch_sync(pubsub, quiet)
        if message is not None:
            yield _as_client_pong(message)
            quiet.heard()


async def close_subscription(pubsub: Any, what: str) -> None:
    """Close the subscription; a failure here must not replace the outcome already reached.

    ``aclose`` drops the connection, and the server ends its subscriptions with it. An ``unsubscribe`` before it
    would be one more command, which can wait for a reconnect while Redis is away.
    """
    try:
        await pubsub.aclose()
    except Exception as exc:  # noqa: BLE001 - teardown must not mask the real outcome
        logger.debug("%s: closing the subscription failed: %s", what, exc)
