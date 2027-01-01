# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pass live events between the backend's processes over Redis pub/sub (#24508).

This is the transport of the one live-event bus, not a second bus: ``LiveEventManager`` keeps the
subscribers, and they are authorised exactly as before. It uses the Redis client and the plain
publish/subscribe of ``chat_workflow/turn_cancel_bus.py``. ``autobot_shared/message_bus.py`` was not
used: it stores every message for 14 days, and an event's content must not be kept there.

One script numbers an event, records it for replay and publishes it. Redis runs it without
interruption, so every process receives the events of a channel in number order.

A process whose listener is up delivers its own events from the listener, like everyone else's. One
whose listener is not up delivers them itself and says so in the message (``direct``), so that it does
not deliver them a second time. A task worker never listens; it only publishes.

Without Redis nothing is relayed and the caller delivers in its own process, as before. Pub/sub keeps
nothing for an absent listener, so after an outage the clients are told to resync. Nothing from a
message's content is logged.
"""

import asyncio
import json
import logging
import uuid
from typing import Any, Awaitable, Callable

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, rearm_once
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from constants.event_stream_constants import (
    CHANNEL_STREAM_MAX_ENTRIES,
    CHANNEL_STREAM_TTL_SECONDS,
    LIVE_RELAY_CHANNEL,
    LIVE_RELAY_RETRY_SECONDS,
)
from events.channel_stream import ChannelEventStream
from events.client_sender import CLIENT_SEND_TIMEOUT_S

logger = get_logger(__name__)

# KEYS: sequence, replay stream. ARGV: event as a JSON object without its id, relay channel,
# header, "1" to record it for replay, replay length, replay lifetime.
_NUMBER_RECORD_AND_PUBLISH = """
local id = redis.call('INCR', KEYS[1])
local body = '{"event_id": ' .. string.format('%d', id) .. ', ' .. string.sub(ARGV[1], 2)
if ARGV[4] == '1' then
  redis.call('XADD', KEYS[2], 'MAXLEN', '~', ARGV[5], '*', 'event_id', string.format('%d', id), 'data', body)
  redis.call('EXPIRE', KEYS[2], ARGV[6])
end
redis.call('PUBLISH', ARGV[2], ARGV[3] .. '\\n' .. body)
return id
"""
_EVENT = "event"
_PUBLISH_FAILED = "live-relay-publish"


def _encode(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


async def _main_redis() -> Any:
    return await get_async_redis_client(database="main")


class LiveEventRelay:
    """One process's link to the others: publishes, and listens once :meth:`start` was called."""

    def __init__(self, on_event: Callable[[dict], Awaitable[None]], on_gap: Callable[[], Awaitable[None]]) -> None:
        self.origin = uuid.uuid4().hex
        self.listening = False
        self.redis: Callable[[], Awaitable[Any]] = _main_redis  # where this process's client comes from
        self._on_event = on_event
        self._on_gap = on_gap
        self._handlers: dict[str, Callable[[dict], None]] = {}
        self._task: asyncio.Task | None = None
        self._lost = False
        self._joined_before = False

    def on(self, kind: str, handler: Callable[[dict], None]) -> None:
        """Hand messages of *kind* sent by another process to *handler*; it must not block."""
        self._handlers[kind] = handler

    def start(self) -> None:
        """Listen for the other processes' messages until :meth:`stop`."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="live-event-relay")

    async def stop(self) -> None:
        """Stop listening; a no-op when not started."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.listening = False

    async def publish_event(self, channel: str, message: dict, durable: bool) -> tuple[dict, bool] | None:
        """Number, record and publish *message*.

        Returns the numbered message and whether the caller has to deliver it to its own clients, or
        ``None`` when Redis did not take it.
        """
        direct = not self.listening
        header = _encode({"kind": _EVENT, "origin": self.origin, "direct": direct})
        try:
            redis = await self.redis()
            if redis is None:
                return None
            event_id = await redis.eval(
                _NUMBER_RECORD_AND_PUBLISH,
                2,
                *ChannelEventStream.keys(channel),
                _encode(message),
                LIVE_RELAY_CHANNEL,
                header,
                "1" if durable else "0",
                CHANNEL_STREAM_MAX_ENTRIES,
                CHANNEL_STREAM_TTL_SECONDS,
            )
            numbered = {**message, "event_id": int(event_id)}
        except Exception as exc:
            self._publish_failed(exc)
            return None
        rearm_once(logger.name, _PUBLISH_FAILED)
        return numbered, direct

    async def send(self, kind: str, body: dict) -> None:
        """Publish *body* to the other processes' handler for *kind*; nothing is stored."""
        header = _encode({"kind": kind, "origin": self.origin})
        try:
            redis = await self.redis()
            if redis is None:
                return
            await redis.publish(LIVE_RELAY_CHANNEL, f"{header}\n{_encode(body)}")
        except Exception as exc:
            self._publish_failed(exc)

    def _publish_failed(self, exc: Exception) -> None:
        log_once(
            logger,
            logging.WARNING,
            _PUBLISH_FAILED,
            "Live events are not reaching the other processes: publishing failed (%s)",
            type(exc).__name__,
        )

    async def _run(self) -> None:
        while True:
            try:
                await self._listen()
                self._note_lost("listener ended")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._note_lost(type(exc).__name__)
            await asyncio.sleep(LIVE_RELAY_RETRY_SECONDS)

    def _note_lost(self, reason: str) -> None:
        """Say once per outage that the other processes are not heard."""
        if not self._lost:
            logger.warning("Live events of other processes are not received (%s); retrying", reason)
        self._lost = True

    async def _listen(self) -> None:
        redis = await self.redis()
        if redis is None:
            raise ConnectionError("no Redis client")
        pubsub = redis.pubsub()
        try:
            await pubsub.subscribe(LIVE_RELAY_CHANNEL)
            async for frame in pubsub.listen():
                if frame.get("type") == "subscribe":
                    await self._joined()
                elif frame.get("type") == "message":
                    await self._receive(frame["data"])
        finally:
            self.listening = False
            await self._close(pubsub)

    async def _joined(self) -> None:
        """Redis confirmed the subscription: the first one, or one after a loss.

        The client library can reconnect and subscribe again by itself, so a second confirmation
        means messages may have been missed just as a raised error does.
        """
        missed = self._lost or self._joined_before
        self.listening, self._lost, self._joined_before = True, False, True
        if missed:
            logger.warning("Live events of other processes are received again; clients are told to resync")
            await self._on_gap()

    async def _receive(self, data: Any) -> None:
        try:
            header_text, _, body = str(decode_redis_value(data)).partition("\n")
            header = json.loads(header_text)
            own = header["origin"] == self.origin
            if header["kind"] == _EVENT:
                if not (own and header["direct"]):
                    await self._on_event(json.loads(body))
                return
            handler = self._handlers.get(header["kind"])
            if handler is not None and not own:
                handler(json.loads(body))
        except Exception as exc:  # one bad message must not end the listener
            logger.warning("A relayed live message could not be delivered: %s", type(exc).__name__)

    @staticmethod
    async def _close(pubsub: Any) -> None:
        try:
            await asyncio.wait_for(pubsub.aclose(), CLIENT_SEND_TIMEOUT_S)
        except Exception as exc:
            logger.debug("Closing the relay subscription failed: %s", type(exc).__name__)
