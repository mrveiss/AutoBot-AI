# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Ask every worker process listening on a Redis channel, and collect one answer from each (#24477).

``PUBLISH`` returns how many subscribers it reached, so the asker waits for exactly that many answers and
can say when not all came. The request is JSON: the caller's fields plus ``request_id``. Each listener
answers with a JSON object on ``reply_prefix + request_id`` that names its subscription in
:data:`LISTENER_FIELD`, so an answer that arrives twice, as after a publish the client repeats, counts once.
One process can hold several subscriptions, and each is counted. This is a question and its answers between workers,
not an event bus: nothing is stored and no client hears it (``docs/developer/EVENT_STATE_DOCTRINE.md``).

The caller gets its own Redis client and decides what no client, no listener and a missing answer mean.
Errors from Redis, and an answer the caller's ``read`` refuses, are raised at once, not turned into an outcome.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

#: The field of an answer with an id of the answering subscription, new for each one.
LISTENER_FIELD = "listener"


@dataclass(frozen=True)
class WorkerReplies:
    """What ``read`` made of the answers that came in time, and how many workers were listening.

    ``listening`` is None when Redis was not there to ask.
    """

    answers: tuple[Any, ...]
    listening: int | None

    @property
    def all_answered(self) -> bool:
        """True also when nobody was listening; False when the question could not be asked."""
        return self.listening is not None and len(self.answers) >= self.listening


async def close_subscription(pubsub: Any, what: str) -> None:
    """Close the subscription; a failure here must not replace the outcome already reached.

    ``aclose`` drops the connection, and the server ends its subscriptions with it. An ``unsubscribe`` before it
    would be one more command, which can wait for a reconnect while Redis is away.
    """
    try:
        await pubsub.aclose()
    except Exception as exc:  # noqa: BLE001 - teardown must not mask the real outcome
        logger.debug("%s: closing the subscription failed: %s", what, exc)


async def _collect(
    pubsub: Any, expected: int, answers: list[Any], read: Callable[[dict], Any], timeout: float, what: str
) -> None:
    """Append what *read* makes of each answer until *expected* are in or *timeout* seconds have passed."""
    answered = set()
    try:
        async with asyncio.timeout(timeout):
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                answer = json.loads(decode_redis_value(message["data"]))
                listener = answer.get(LISTENER_FIELD)  # none from a worker that is older than the field
                if listener is not None and listener in answered:
                    continue
                answered.add(listener)
                answers.append(read(answer))
                if len(answers) >= expected:
                    return
    except TimeoutError:
        logger.warning("%s: %d of %d workers acked in time", what, len(answers), expected)


async def ask_every_worker(
    redis: Any,
    channel: str,
    reply_prefix: str,
    fields: dict,
    *,
    read: Callable[[dict], Any],
    timeout: float,
    what: str,
) -> WorkerReplies:
    """Publish *fields* on *channel* and collect the answers; *redis* is an async client or None.

    *read* takes what the caller needs out of one answer and raises for an answer that does not have it.
    """
    if redis is None:
        return WorkerReplies((), None)
    request_id = uuid.uuid4().hex
    reply_channel = reply_prefix + request_id
    answers: list[Any] = []
    pubsub = redis.pubsub()
    try:
        await pubsub.subscribe(reply_channel)  # before publishing, or a fast answer is missed
        listening = int(await redis.publish(channel, json.dumps({**fields, "request_id": request_id})))
        if listening:
            await _collect(pubsub, listening, answers, read, timeout, what)
        return WorkerReplies(tuple(answers), listening)
    finally:
        await close_subscription(pubsub, what)
