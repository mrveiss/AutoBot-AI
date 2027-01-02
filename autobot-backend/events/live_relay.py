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
interruption, so every process receives the events of a channel in number order. Each publish carries
a token of its own, so a script the client library sends again does nothing the second time.

A process whose listener is up delivers its own events from the listener, like everyone else's. One
whose listener is not up delivers them itself and says so in the message (``direct``), so that it does
not deliver them a second time. A task worker never listens; it only publishes.

When a publish goes wrong:

* Redis wrote nothing (no client, or it refused the script): the caller delivers in its own process,
  as before, and the other processes are told to resync. Nothing is owed to them where Redis is
  switched off by configuration, or where there is no client and no listener was started.
* Redis recorded the event but refused to publish it: the caller delivers it, under that number.
* No answer came (a refused connection too): nobody knows whether the script ran, so the event is not
  sent again. The publishing process delivers it to its own clients at once, without a number, unless
  its listener already did, and drops a relayed copy that arrives later. The other processes get the
  relayed copy if the script ran, and are told to resync. The channel's replay is marked as incomplete.

A local copy carries no ``event_id``: a client resumes from the highest number it has seen, and a
number taken now could be above events it never got.

A resync that is owed to the others is tried again until Redis takes it, waiting longer after each
round that fails; a publish that succeeds, or a subscription joined again, ends the wait. It is given up
only where Redis refuses it for good, and what is still owed at shutdown is lost. A resync for an event
that is mirrored to ``global`` is owed to that channel too.

Pub/sub keeps nothing for an absent listener, so after an outage the clients are told to resync. A
subscription that no longer answers a ping counts as lost. Nothing from a message's content is logged.
Telling a client to resync does not make every view read its state again (#24556).
"""

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Awaitable, Callable

from redis.exceptions import NoPermissionError, RedisError, ResponseError

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, rearm_once
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_subscription import subscription_messages
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import TTL_1_MINUTE
from constants.event_stream_constants import (
    CHANNEL_STREAM_KEY_PREFIX,
    CHANNEL_STREAM_MAX_ENTRIES,
    CHANNEL_STREAM_TTL_SECONDS,
    LIVE_RELAY_CHANNEL,
    LIVE_RELAY_PING_SECONDS,
    LIVE_RELAY_PING_WAIT_SECONDS,
    LIVE_RELAY_RETRY_MAX_SECONDS,
    LIVE_RELAY_RETRY_SECONDS,
)
from events.channel_stream import ChannelEventStream
from events.client_sender import CLIENT_SEND_TIMEOUT_S

logger = get_logger(__name__)

# KEYS: sequence, replay stream, lost-write marker, publish token. ARGV: event as a JSON object
# without its id, relay channel, header, "1" to record it for replay, replay length, replay lifetime,
# token lifetime. Returns the event's number, negated when it could not be published.
_NUMBER_RECORD_AND_PUBLISH = """
local done = redis.call('GET', KEYS[4])
if done then return tonumber(done) end
local id = redis.call('INCR', KEYS[1])
local number = string.format('%d', id)
local body = '{"event_id": ' .. number .. ', ' .. string.sub(ARGV[1], 2)
if ARGV[4] == '1' then
  local added = redis.pcall('XADD', KEYS[2], 'MAXLEN', '~', ARGV[5], '*', 'event_id', number, 'data', body)
  if type(added) == 'table' and added.err then
    if id > tonumber(redis.call('GET', KEYS[3]) or '0') then redis.call('SET', KEYS[3], number, 'EX', ARGV[6]) end
  else
    redis.call('EXPIRE', KEYS[2], ARGV[6])
  end
end
local sent = redis.pcall('PUBLISH', ARGV[2], ARGV[3] .. '\\n' .. body)
if type(sent) == 'table' and sent.err then id = -id end
redis.call('SET', KEYS[4], string.format('%d', id), 'EX', ARGV[7])
return id
"""
# KEYS: sequence, lost-write marker. ARGV: relay channel, message, marker lifetime. It takes a number
# above any a client can hold, so that every resume from before it is answered with resync.
_MARK_LOST_AND_ANNOUNCE = """
local id = redis.call('INCR', KEYS[1])
if id > tonumber(redis.call('GET', KEYS[2]) or '0') then
  redis.call('SET', KEYS[2], string.format('%d', id), 'EX', ARGV[3])
end
redis.call('PUBLISH', ARGV[1], ARGV[2])
return id
"""
_EVENT = "event"
_GAP = "gap"
_PUBLISH_FAILED = "live-relay-publish"
# Refusals that do not pass by themselves. What else a server answers (out of memory, read-only, busy)
# does, so the resync stays owed.
_NEVER_PASSES = ("ACL failure", "NOPERM", "Error compiling script", "WRONGTYPE", "unknown command")
_KEPT_TOKENS_MAX = 10_000  # publishes delivered without an answer, whose late copy is still expected


def _encode(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _relay_channel(redis: Any) -> str:
    """The relay channel of this client's database: pub/sub crosses databases, the keys do not."""
    return f"{LIVE_RELAY_CHANNEL}:{redis.connection_pool.connection_kwargs.get('db', 0)}"


def _is_permanent(exc: ResponseError) -> bool:
    return isinstance(exc, NoPermissionError) or any(text in str(exc) for text in _NEVER_PASSES)


async def _main_redis() -> Any:
    return await get_async_redis_client(database="main")


class LiveEventRelay:
    """One process's link to the others: publishes, and listens once :meth:`start` was called."""

    def __init__(self, on_event: Callable[[dict], Awaitable[None]], on_gap: Callable[..., Awaitable[None]]) -> None:
        self.origin = uuid.uuid4().hex
        self.listening = False
        self.redis: Callable[[], Awaitable[Any]] = _main_redis  # where this process's client comes from
        self._on_event = on_event
        self._on_gap = on_gap  # called with a channel, or with nothing for all of them
        self._handlers: dict[str, Callable[[dict], None]] = {}
        self._ticks: dict[str, Callable[[], Awaitable[None]]] = {}
        self._ticking: dict[str, asyncio.Task] = {}  # the last run of each periodic work
        self._task: asyncio.Task | None = None
        self._lost = False
        self._joined_before = False
        self._answered = asyncio.Event()
        self._delay = LIVE_RELAY_RETRY_SECONDS
        self._owed: dict[str, bool] = {}  # channel the others must resync -> mark the replay
        self._open: dict[str, bool] = {}  # token of a publish awaiting Redis -> the listener delivered it
        self._kept_out: dict[str, float] = {}  # token delivered without an answer -> drop its copy until then
        self._settling: asyncio.Task | None = None
        self._wake = asyncio.Event()  # ends the wait before the next round of owed resyncs
        self.mirrored: frozenset[str] = frozenset()  # event types whose clients are on `global` too

    def on(self, kind: str, handler: Callable[[dict], None]) -> None:
        """Hand messages of *kind* sent by another process to *handler*; it must not block."""
        self._handlers[kind] = handler

    def every_ping(self, name: str, work: Callable[[], Awaitable[None]]) -> None:
        """Run *work* after each answered ping of the subscription, so that it needs no timer of its own."""
        self._ticks[name] = work

    def start(self) -> None:
        """Listen for the other processes' messages until :meth:`stop`."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="live-event-relay")

    async def stop(self) -> None:
        """Stop listening and announcing; a no-op when neither runs."""
        tasks = [task for task in (self._task, self._settling, *self._ticking.values()) if task is not None]
        self._task = self._settling = None
        self._ticking.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.listening = False

    async def publish_event(self, channel: str, message: dict, durable: bool) -> tuple[dict | None, bool] | None:
        """Number, record and publish *message*.

        Returns the message and whether the caller has to deliver it to its own clients, or ``None``
        when Redis wrote nothing, so the caller delivers as without a relay. When no answer came the
        message has no number, and is ``None`` if the listener has delivered it already.
        """
        direct = not self.listening
        redis = await self._client()
        if redis is None:
            if self._task is not None and config.redis.enabled:  # not reachable now, as opposed to never
                self._owe_event(channel, message, mark=True)
            return None
        token = uuid.uuid4().hex
        self._open[token] = False
        try:
            signed = int(await self._record_and_publish(redis, channel, message, durable, direct, token))
        except ResponseError as exc:  # Redis refused the script: nothing was written
            self._publish_failed(exc)
            self._owe_event(channel, message, mark=False)
            return None
        except (RedisError, OSError, asyncio.TimeoutError) as exc:  # it may or may not have run
            self._publish_failed(exc)
            return self._unanswered(channel, message, token)
        except Exception as exc:  # failed on this side, before anything was sent
            self._publish_failed(exc)
            self._owe_event(channel, message, mark=True)
            return None
        finally:
            self._open.pop(token, None)
        if signed < 0:
            self._publish_failed(PermissionError())
        else:
            rearm_once(logger.name, _PUBLISH_FAILED)
            self._wake.set()
        return {**message, "event_id": abs(signed)}, direct or signed < 0

    def _unanswered(self, channel: str, message: dict, token: str) -> tuple[dict | None, bool]:
        """The script may or may not have run: deliver here unless the listener already did."""
        self._owe_event(channel, message, mark=True)
        if self._open[token]:
            return None, False
        self._keep_out(token)
        return message, True

    def _keep_out(self, token: str) -> None:
        """Remember that *token* was delivered here, for as long as Redis keeps the token itself."""
        now = time.monotonic()
        self._kept_out[token] = now + TTL_1_MINUTE
        while len(self._kept_out) > _KEPT_TOKENS_MAX or next(iter(self._kept_out.values())) <= now:
            del self._kept_out[next(iter(self._kept_out))]

    def _take_own(self, token: str) -> bool:
        """Whether the relayed copy of this process's own publish is still to be delivered here."""
        if token in self._kept_out:
            return False
        if token in self._open:
            self._open[token] = True
        return True

    async def send(self, kind: str, body: dict) -> None:
        """Publish *body* to the other processes' handler for *kind*; nothing is stored."""
        redis = await self._client()
        if redis is None:
            return
        try:
            await redis.publish(_relay_channel(redis), self._frame(kind, body))
        except Exception as exc:
            self._publish_failed(exc)

    async def _client(self) -> Any:
        try:
            return await self.redis()
        except Exception as exc:
            self._publish_failed(exc)
            return None

    def _frame(self, kind: str, body: dict) -> str:
        return _encode({"kind": kind, "origin": self.origin}) + "\n" + _encode(body)

    async def _record_and_publish(
        self, redis: Any, channel: str, message: dict, durable: bool, direct: bool, token: str
    ) -> Any:
        return await redis.eval(
            _NUMBER_RECORD_AND_PUBLISH,
            4,
            *ChannelEventStream.keys(channel),
            f"{CHANNEL_STREAM_KEY_PREFIX}published:{token}",
            _encode(message),
            _relay_channel(redis),
            _encode({"kind": _EVENT, "origin": self.origin, "direct": direct, "token": token}),
            "1" if durable else "0",
            CHANNEL_STREAM_MAX_ENTRIES,
            CHANNEL_STREAM_TTL_SECONDS,
            TTL_1_MINUTE,
        )

    def _owe_event(self, channel: str, message: dict, *, mark: bool) -> None:
        """Owe *channel* a resync for *message*, and `global` one where the event is mirrored there."""
        self._owe(channel, mark=mark)
        if channel != "global" and message.get("event_type") in self.mirrored:
            self._owe("global", mark=False)

    def _owe(self, channel: str, *, mark: bool) -> None:
        """Note that the others must resync *channel*; one announcement covers all that arrive meanwhile."""
        self._owed[channel] = mark or self._owed.get(channel, False)
        if self._settling is None or self._settling.done():
            self._settling = asyncio.create_task(self._settle_owed(), name="live-event-relay-resync")

    async def _settle_owed(self) -> None:
        delay = LIVE_RELAY_RETRY_SECONDS
        self._wake = asyncio.Event()  # a new one: an event belongs to the loop that first waited on it
        while self._owed:
            try:
                await asyncio.wait_for(self._wake.wait(), delay)
                delay = LIVE_RELAY_RETRY_SECONDS
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            reached = await self._settle_round()
            delay = LIVE_RELAY_RETRY_SECONDS if reached else min(delay * 2, LIVE_RELAY_RETRY_MAX_SECONDS)

    async def _settle_round(self) -> bool:
        """Announce each owed resync; the first that does not reach Redis ends the round."""
        for channel in list(self._owed):
            if not await self._settle(channel):
                return False
        return True

    async def _settle(self, channel: str) -> bool:
        """Announce the resync owed for *channel*. False: Redis did not take it, and it stays owed."""
        mark = self._owed.pop(channel)
        try:
            redis = await self._client()
            if redis is None:
                raise ConnectionError("no Redis client")
            frame = self._frame(_GAP, {"channel": channel})
            if mark:
                sequence, _stream, broken = ChannelEventStream.keys(channel)
                await redis.eval(
                    _MARK_LOST_AND_ANNOUNCE,
                    2,
                    sequence,
                    broken,
                    _relay_channel(redis),
                    frame,
                    CHANNEL_STREAM_TTL_SECONDS,
                )
            else:
                await redis.publish(_relay_channel(redis), frame)
        except Exception as exc:
            self._publish_failed(exc)
            if isinstance(exc, ResponseError) and _is_permanent(exc):
                return True  # the others cannot be told, and trying again changes nothing
            self._owe(channel, mark=mark)
            return False
        return True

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
            await asyncio.sleep(self._delay)
            self._delay = min(self._delay * 2, LIVE_RELAY_RETRY_MAX_SECONDS)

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
        parts: list[asyncio.Task] = []
        try:
            await pubsub.subscribe(_relay_channel(redis))
            parts = [asyncio.create_task(self._read(pubsub)), asyncio.create_task(self._watch(pubsub))]
            done, _pending = await asyncio.wait(parts, return_when=asyncio.FIRST_COMPLETED)
            for part in done:
                part.result()
        finally:
            self.listening = False
            for part in parts:
                part.cancel()
            await asyncio.gather(*parts, return_exceptions=True)
            await self._close(pubsub)

    async def _read(self, pubsub: Any) -> None:
        async for frame in subscription_messages(pubsub):
            self._answered.set()
            if frame.get("type") == "subscribe":
                await self._joined()
            elif frame.get("type") == "message":
                await self._receive(frame["data"])

    async def _watch(self, pubsub: Any) -> None:
        """Ping the subscription: a half-open connection raises nothing by itself for many minutes."""
        while True:
            await asyncio.sleep(LIVE_RELAY_PING_SECONDS)
            self._answered.clear()
            await asyncio.wait_for(pubsub.ping(), LIVE_RELAY_PING_WAIT_SECONDS)
            await asyncio.wait_for(self._answered.wait(), LIVE_RELAY_PING_WAIT_SECONDS)
            for name, work in list(self._ticks.items()):
                self._tick(name, work)

    def _tick(self, name: str, work: Callable[[], Awaitable[None]]) -> None:
        """Start *work* beside the pings, which it must not delay; skipped while its last run goes on."""
        running = self._ticking.get(name)
        if running is None or running.done():
            self._ticking[name] = asyncio.create_task(self._run_tick(name, work), name=f"live-event-relay-{name}")

    @staticmethod
    async def _run_tick(name: str, work: Callable[[], Awaitable[None]]) -> None:
        try:
            await work()
        except Exception as exc:
            logger.warning("Periodic work %s failed: %s", name, type(exc).__name__)

    async def _joined(self) -> None:
        """Redis confirmed the subscription: the first one, or one after a loss.

        The client library can reconnect and subscribe again by itself, so a second confirmation
        means messages may have been missed just as a raised error does.
        """
        missed = self._lost or self._joined_before
        self.listening, self._lost, self._joined_before = True, False, True
        self._delay = LIVE_RELAY_RETRY_SECONDS
        self._wake.set()
        if missed:
            logger.warning("Live events of other processes are received again; clients are told to resync")
            await self._on_gap()

    async def _receive(self, data: Any) -> None:
        try:
            header_text, _, body = str(decode_redis_value(data)).partition("\n")
            header = json.loads(header_text)
            own = header["origin"] == self.origin
            if header["kind"] == _EVENT:
                if not own or (not header["direct"] and self._take_own(header["token"])):
                    await self._on_event(json.loads(body))
                return
            if header["kind"] == _GAP:
                if not own:
                    await self._on_gap(json.loads(body)["channel"])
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
