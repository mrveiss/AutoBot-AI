#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The agent peer channels: each delivers a message to its **recipient** (#16986).

Moved out of ``protocols/agent_communication.py``, which re-exports every name here.

Both channels used to deliver to their own owner. ``DirectCommunicationChannel.send``
queued a message on its own queue, and ``RedisCommunicationChannel`` pushed to and
popped from its own key. ``header.recipient`` was never read, so a request an agent
sent was answered by the sender itself.

A channel is now bound to the agent that owns it (``bind``). While it is open, it is
registered under that agent's id as the agent's inbound destination. One live owner
per id: a second channel claiming a live id is refused, never silently swapped in
(#16946), and a channel only ever withdraws its own registration. ``send`` delivers to
``header.recipient`` and refuses a message with no recipient, or one addressed to an
agent this channel cannot reach. Broadcast is the protocol's job: it sends one
addressed copy to each id in ``recipients()``.

- **Direct:** in-process. A process-wide directory maps an agent id to its inbound
  queue.
- **Redis:** each owner reads its own inbox, a sorted set ordered by ``(-priority,
  arrival)`` (#23266). A second sorted set holds each listening id
  with the time it last refreshed, and a hash names the channel instance that owns it.
  The protocol's heartbeat refreshes the registration, but only while the channel's
  listener is running. So an agent that died, or whose listener died, stops being a
  destination after ``REGISTRATION_TTL_SECONDS``. Times are the **Redis server's**
  (``TIME``), so clock skew between hosts cannot make a live agent look stale. An
  inbox is capped at ``INBOX_MAX_LENGTH`` (the lowest-priority, newest dropped, logged)
  and expires ``INBOX_TTL_SECONDS`` after its last write, so no inbox grows without bound.
  Claiming an id is one atomic script: it checks for a live holder and writes the
  claim and a fresh registration together, so two channels racing for one id cannot
  both win. A channel that finds its claim taken stops reading the inbox, so two
  listeners never split it.

**Loss window.** A message is accepted only for a registered recipient, so nothing
piles up for an agent that is gone. But an agent that dies stays registered for up to
``REGISTRATION_TTL_SECONDS``. Messages sent to it in that window wait in its inbox, and
if no channel claims that id within ``INBOX_TTL_SECONDS`` of the last write, they
expire unread. A channel that takes over a stale id logs how many messages it found
waiting.

Until #16962 authenticates the envelope, anything with write access to Redis can push
to any inbox. The caps above bound what such a writer can cost a recipient; they do
not authenticate it.

**Priority (#23261, #23266).** ``MessageHeader.priority`` is honoured wherever a message
waits to be taken: the direct inbox, the Redis channel's local delivery queue, the
protocol's handler backlog (all :class:`PriorityInbox` / :class:`PriorityBacklog`), and
the Redis inbox itself. That inbox is a sorted set scored ``-priority * 2**40 + sequence``
(the sequence is a per-inbox ``INCR``), popped with ``BZPOPMIN``, so a higher priority is
taken first even while it waits behind lower ones in Redis, and equal priorities stay
FIFO. The write (add, cap, expire) is one Lua script, so the sequence and the cap cannot
interleave with another sender. Over the cap the *lowest*-priority, newest entries go
first, so a flood of low-priority traffic cannot evict an urgent message.

**Rolling update.** Before #23266 an inbox was a list at ``inbox_key``, written with
``RPUSH`` and read with ``BLPOP``. The sorted set lives at a different key
(``queue_key``), so the two forms never collide. A reader drains any list left at
``inbox_key`` before it blocks on the sorted set: a message an older sender wrote is
delivered, not dropped. (An older *reader* only reads the list, so a mixed fleet must
update readers before senders to the same recipient; a sender cannot tell.)
"""

from __future__ import annotations

import asyncio
import functools
import heapq
import itertools
import logging
import uuid
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, Dict, Set

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.redis_client import get_redis_client
from autobot_shared.redis_utils import decode_redis_value
from constants.threshold_constants import TimingConstants

if TYPE_CHECKING:
    from protocols.agent_communication import StandardMessage

logger = get_logger(__name__)

#: Prefix of each agent's legacy (pre-#23266) Redis inbox list; read and drained, no longer written.
INBOX_KEY_PREFIX = "autobot:agent_comm:inbox:"
#: Prefix of each agent's Redis inbox sorted set, ordered by (-priority, arrival).
QUEUE_KEY_PREFIX = "autobot:agent_comm:pq:"
#: Prefix of the per-inbox arrival counter that breaks ties between equal priorities.
QUEUE_SEQ_PREFIX = "autobot:agent_comm:pqseq:"
#: Score width reserved for the arrival sequence; a priority rank is multiplied by it. Python
#: and Lua doubles are exact to 2**53, and 5 ranks * 2**40 stays far below that.
QUEUE_SEQ_SPAN = 2**40
#: Redis sorted set: agent id -> Redis server time of its channel's last refresh.
REGISTERED_KEY = "autobot:agent_comm:registered"
#: Redis hash: agent id -> the channel instance that owns its registration.
OWNERS_KEY = "autobot:agent_comm:owners"
#: How long an agent stays reachable over Redis after its last refresh. The protocol
#: refreshes on every heartbeat (``TimingConstants.SHORT_TIMEOUT``, 30 s), so the
#: default drops an agent after three missed beats.
REGISTRATION_TTL_SECONDS = env_int("AUTOBOT_AGENT_COMM_REGISTRATION_TTL_SECONDS", 90)
#: Most messages an inbox holds; beyond it the oldest are dropped.
INBOX_MAX_LENGTH = env_int("AUTOBOT_AGENT_COMM_INBOX_MAX_LENGTH", 1000)
#: Seconds an inbox survives after its last write, so an abandoned one is reclaimed.
INBOX_TTL_SECONDS = env_int("AUTOBOT_AGENT_COMM_INBOX_TTL_SECONDS", 3600)


#: Claim *owner* for *instance* unless another instance holds it with a fresh registration.
#: KEYS: owners hash, registrations zset. ARGV: owner, instance, now, ttl.
#: Returns 0 refused, 1 claimed, 2 claimed from a stale holder.
_CLAIM_SCRIPT = """
local holder = redis.call('HGET', KEYS[1], ARGV[1])
local took_over = 0
if holder and holder ~= ARGV[2] then
  local score = redis.call('ZSCORE', KEYS[2], ARGV[1])
  if score and tonumber(score) >= tonumber(ARGV[3]) - tonumber(ARGV[4]) then return 0 end
  took_over = 1
end
redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
redis.call('ZADD', KEYS[2], ARGV[3], ARGV[1])
return 1 + took_over
"""


#: Add a message to a priority inbox, cap it and re-arm it, atomically.
#: KEYS: inbox zset, arrival counter. ARGV: payload, rank, cap, ttl, seq span.
#: Returns the inbox's size before the cap. Over the cap, the highest scores (lowest priority,
#: newest) are popped, so an urgent message is never the one shed.
_PUSH_SCRIPT = """
local seq = redis.call('INCR', KEYS[2])
local score = tonumber(ARGV[2]) * tonumber(ARGV[5]) + (seq % tonumber(ARGV[5]))
redis.call('ZADD', KEYS[1], score, seq .. '|' .. ARGV[1])
local size = redis.call('ZCARD', KEYS[1])
if size > tonumber(ARGV[3]) then redis.call('ZPOPMAX', KEYS[1], size - tonumber(ARGV[3])) end
redis.call('EXPIRE', KEYS[1], ARGV[4])
redis.call('EXPIRE', KEYS[2], ARGV[4])
return size
"""


class ChannelOwnerCollisionError(RuntimeError):
    """A second channel claimed an agent id that a live channel already owns."""


def inbox_key(agent_id: str) -> str:
    """The legacy Redis list *agent_id*'s channel still drains (written before #23266)."""
    return f"{INBOX_KEY_PREFIX}{agent_id}"


def queue_key(agent_id: str) -> str:
    """The Redis sorted set holding *agent_id*'s inbox, ordered by ``(-priority, arrival)``."""
    return f"{QUEUE_KEY_PREFIX}{agent_id}"


@functools.cache
def _priority_types() -> tuple[type, Any]:
    """``(MessagePriority, _parse_priority)``, resolved once.

    They live in ``agent_communication``, which imports this module, so they cannot be
    imported at the top; the first push resolves them and every later one reuses them.
    """
    from protocols.agent_communication import MessagePriority, _parse_priority

    return MessagePriority, _parse_priority


def _priority_rank(message: StandardMessage) -> int:
    """Sort key of *message*: smaller is taken first, so a higher priority is more negative.

    A priority that is not a ``MessagePriority`` (None, a raw int or str off the wire) goes
    through the protocol's ``_parse_priority``; None or a value it cannot read is NORMAL.
    """
    priority_type, parse = _priority_types()
    priority = message.header.priority
    if not isinstance(priority, priority_type):
        try:
            priority = parse(priority)
        except (ValueError, KeyError):
            log_once(
                logger,
                logging.WARNING,
                f"unknown-priority:{priority!r:.40}",
                "Unknown priority %r (first seen on %s); treating it as NORMAL",
                priority,
                message.header.message_id,
            )
            priority = priority_type.NORMAL
    return -priority.value


class _PriorityHeap:
    """A heap of items taken by ``(-priority, arrival)``: highest priority first, FIFO within one."""

    def __init__(self) -> None:
        self._heap: list[tuple[int, int, Any]] = []
        self._arrivals = itertools.count()

    def push(self, message: StandardMessage, item: Any) -> None:
        heapq.heappush(self._heap, (_priority_rank(message), next(self._arrivals), item))

    def pop(self) -> Any:
        return heapq.heappop(self._heap)[2]

    def clear(self) -> None:
        self._heap.clear()

    def __len__(self) -> int:
        return len(self._heap)


class PriorityInbox(asyncio.Queue):
    """An ``asyncio.Queue`` of messages that yields the highest ``header.priority`` first (#23261)."""

    def _init(self, maxsize: int) -> None:
        self._queue = _PriorityHeap()

    def _put(self, message: StandardMessage) -> None:
        self._queue.push(message, message)

    def _get(self) -> StandardMessage:
        return self._queue.pop()


class PriorityBacklog(_PriorityHeap):
    """Handler backlog of ``(message, channel_id)`` pairs, with the deque calls the protocol makes."""

    def append(self, entry: tuple[StandardMessage, str]) -> None:
        self.push(entry[0], entry)

    def popleft(self) -> tuple[StandardMessage, str]:
        return self.pop()

    def displace(self, entry: tuple[StandardMessage, str]) -> tuple[StandardMessage, str]:
        """Admit *entry* into a full backlog and return the entry dropped for it.

        An arrival that outranks the lowest-ranked queued entry evicts it (the newest among
        equals) and is queued; otherwise the arrival itself is the one dropped.

        The scan and re-heapify are O(n), at most once per arrival and only while the backlog
        is at its cap, so the cost is bounded by ``INBOX_MAX_LENGTH`` (the protocol's cap).
        """
        if not self._heap:  # a zero-length cap: nothing to evict, the arrival is the one dropped
            return entry
        worst = max(range(len(self._heap)), key=lambda i: self._heap[i][:2])
        if _priority_rank(entry[0]) >= self._heap[worst][0]:
            return entry
        victim = self._heap[worst][2]
        self._heap[worst] = self._heap[-1]
        self._heap.pop()
        heapq.heapify(self._heap)
        self.append(entry)
        return victim


class CommunicationChannel(ABC):
    """Abstract base class for communication channels"""

    def __init__(self, channel_id: str):
        """Initialize communication channel with ID and inactive state."""
        self.channel_id = channel_id
        self.is_active = False
        self.owner: str | None = None

    def bind(self, owner: str) -> None:
        """Make this channel *owner*'s: the destination for messages addressed to it."""
        self.owner = owner

    async def recipients(self) -> Set[str]:
        """The agent ids this channel can deliver to. None by default."""
        return set()

    async def refresh(self) -> None:
        """Re-advertise the owner as reachable. Nothing to renew by default."""

    @abstractmethod
    async def send(self, message: StandardMessage) -> bool:
        """Deliver *message* to ``message.header.recipient``. False if it cannot reach it."""

    @abstractmethod
    async def receive(self, timeout: float | None = None) -> StandardMessage | None:
        """Receive a message from the channel"""

    @abstractmethod
    async def close(self):
        """Close the communication channel"""


class RedisCommunicationChannel(CommunicationChannel):
    """Redis-based communication channel: reads its owner's inbox, writes to the recipient's."""

    def __init__(self, channel_id: str):
        """Initialize Redis channel with client connection and message queue."""
        super().__init__(channel_id)
        self.redis_client = get_redis_client()
        self.message_queue = PriorityInbox()
        self.listener_task = None
        self.instance = uuid.uuid4().hex

    @property
    def channel_key(self) -> str:
        """The inbox this channel reads: its owner's, once bound."""
        return inbox_key(self.owner or self.channel_id)

    @property
    def queue_name(self) -> str:
        """The priority inbox this channel reads: its owner's, once bound."""
        return queue_key(self.owner or self.channel_id)

    async def _redis(self, command: str, *args):
        return await asyncio.to_thread(getattr(self.redis_client, command), *args)

    async def _now(self) -> float:
        """The Redis server's clock, which every host shares."""
        seconds, micros = await self._redis("time")
        return int(seconds) + int(micros) / 1_000_000

    async def _listening(self, agent_id: str | None) -> bool:
        """Whether *agent_id*'s channel refreshed within the TTL."""
        if not agent_id:
            return False
        score = await self._redis("zscore", REGISTERED_KEY, agent_id)
        return score is not None and float(score) >= await self._now() - REGISTRATION_TTL_SECONDS

    async def _owns_registration(self) -> bool:
        return (
            self.owner is not None
            and decode_redis_value(await self._redis("hget", OWNERS_KEY, self.owner)) == self.instance
        )

    async def start(self):
        """Claim the owner's registration atomically, then start listening. A live owner is never displaced."""
        if self.owner:
            args = (self.owner, self.instance, await self._now(), REGISTRATION_TTL_SECONDS)
            claimed = int(await self._redis("eval", _CLAIM_SCRIPT, 2, OWNERS_KEY, REGISTERED_KEY, *args))
            if not claimed:
                logger.warning("Refused a second Redis channel for live agent %r", self.owner)
                raise ChannelOwnerCollisionError(f"agent {self.owner!r} already has a live Redis channel")
            if claimed == 2:
                waiting = await self._redis("llen", self.channel_key) + await self._redis("zcard", self.queue_name)
                logger.warning("Took over stale agent id %r; %d messages were waiting for it", self.owner, waiting)
        self.is_active = True
        self.listener_task = asyncio.create_task(self._listen_for_messages())
        await self.refresh()
        logger.info("Redis communication channel %s started", self.channel_id)

    async def _listen_for_messages(self):
        """Background task to listen for incoming messages"""
        from protocols.agent_communication import StandardMessage

        while self.is_active:
            try:
                payload = await asyncio.to_thread(self._pop_payload)
                if payload is not None:
                    await self.message_queue.put(StandardMessage.from_json(payload))
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Error listening for messages: %s", e)
                await asyncio.sleep(TimingConstants.STANDARD_DELAY)

    def _pop_payload(self) -> str | None:
        """The next message's JSON: a legacy-list leftover first, else the best of the sorted set.

        Blocks up to a second on the sorted set (``BZPOPMIN``), so the listener can notice it was
        closed. The ``seq|`` prefix that keeps identical payloads distinct members is stripped.
        """
        legacy = self.redis_client.lpop(self.channel_key)
        if legacy is not None:
            return decode_redis_value(legacy)
        popped = self.redis_client.bzpopmin(self.queue_name, 1)
        if not popped:
            return None
        return (decode_redis_value(popped[1]) or "").partition("|")[2]

    async def refresh(self) -> None:
        """Renew the owner's registration, and prune every registration past its TTL.

        Only while this channel's listener runs and it still owns the registration: a
        refresh for a dead listener would keep an inbox nobody reads looking live.
        """
        if not self.owner:
            return
        if self.listener_task is None or self.listener_task.done():
            logger.error("Redis channel %s has no running listener; not renewing %r", self.channel_id, self.owner)
            return
        if not await self._owns_registration():
            logger.warning(
                "Redis channel %s lost %r to another channel; it stops reading that inbox", self.channel_id, self.owner
            )
            self.is_active = False
            self.listener_task.cancel()
            return
        now = await self._now()
        await self._redis("zadd", REGISTERED_KEY, {self.owner: now})
        await self._redis("zremrangebyscore", REGISTERED_KEY, "-inf", now - REGISTRATION_TTL_SECONDS)

    async def recipients(self) -> Set[str]:
        """Every agent id whose Redis channel refreshed within the TTL."""
        cutoff = await self._now() - REGISTRATION_TTL_SECONDS
        members = await self._redis("zrangebyscore", REGISTERED_KEY, cutoff, "+inf")
        return {decode_redis_value(m) for m in members or ()}

    async def send(self, message: StandardMessage) -> bool:
        """Push *message* onto its recipient's inbox, if that recipient is listening."""
        recipient = message.header.recipient
        try:
            if not await self._listening(recipient):
                logger.debug("Redis channel %s cannot reach recipient %r", self.channel_id, recipient)
                return False
            length = await asyncio.to_thread(self._push, recipient, message)
            if length > INBOX_MAX_LENGTH:
                dropped = length - INBOX_MAX_LENGTH
                logger.warning(
                    "Inbox of %r over %d: dropped the %d lowest-priority", recipient, INBOX_MAX_LENGTH, dropped
                )
            logger.debug("Message sent to %s: %s", recipient, message.header.message_id)
            return True
        except Exception as e:
            logger.error("Failed to send Redis message: %s", e)
            return False

    def _push(self, recipient: str, message: StandardMessage) -> int:
        """Add, cap and re-arm the recipient's priority inbox in one round trip; its size before the cap."""
        args = (message.to_json(), _priority_rank(message), INBOX_MAX_LENGTH, INBOX_TTL_SECONDS, QUEUE_SEQ_SPAN)
        keys = (queue_key(recipient), f"{QUEUE_SEQ_PREFIX}{recipient}")
        return int(self.redis_client.eval(_PUSH_SCRIPT, 2, *keys, *args))

    async def receive(self, timeout: float | None = None) -> StandardMessage | None:
        """Receive a message from the channel"""
        try:
            if timeout:
                message = await asyncio.wait_for(self.message_queue.get(), timeout=timeout)
            else:
                message = await self.message_queue.get()
            return message
        except asyncio.TimeoutError:
            return None
        except Exception as e:
            logger.error("Error receiving message: %s", e)
            return None

    async def close(self):
        """Close the Redis communication channel, and withdraw its owner's registration if it is ours."""
        self.is_active = False
        if await self._owns_registration():
            await self._redis("zrem", REGISTERED_KEY, self.owner)
            await self._redis("hdel", OWNERS_KEY, self.owner)
        if self.listener_task:
            self.listener_task.cancel()
            try:
                await self.listener_task
            except asyncio.CancelledError:
                logger.debug("Listener task cancelled for channel %s", self.channel_id)
        logger.info("Redis communication channel %s closed", self.channel_id)


#: In-process inbound queues of every open direct channel, by owner agent id.
_DIRECT_INBOXES: Dict[str, PriorityInbox] = {}


class DirectCommunicationChannel(CommunicationChannel):
    """Direct in-memory communication channel for same-process agents"""

    def __init__(self, channel_id: str):
        """Initialize direct in-memory channel with message queue."""
        super().__init__(channel_id)
        self.message_queue = PriorityInbox()
        self.is_active = True

    def bind(self, owner: str) -> None:
        """Register this channel's queue as *owner*'s in-process inbox. A live owner is never displaced."""
        held = _DIRECT_INBOXES.get(owner)
        if held is not None and held is not self.message_queue:
            logger.warning("Refused a second direct channel for live agent %r", owner)
            raise ChannelOwnerCollisionError(f"agent {owner!r} already has a live direct channel")
        super().bind(owner)
        _DIRECT_INBOXES[owner] = self.message_queue

    async def recipients(self) -> Set[str]:
        """Every agent id with an open direct channel in this process."""
        return set(_DIRECT_INBOXES)

    async def send(self, message: StandardMessage) -> bool:
        """Put *message* on its recipient's in-process queue, if the recipient is here."""
        try:
            inbox = _DIRECT_INBOXES.get(message.header.recipient or "")
            if not self.is_active or inbox is None:
                return False
            await inbox.put(message)
            logger.debug("Message sent directly to %s: %s", message.header.recipient, message.header.message_id)
            return True
        except Exception as e:
            logger.error("Failed to send direct message: %s", e)
            return False

    async def receive(self, timeout: float | None = None) -> StandardMessage | None:
        """Receive a message from the direct queue"""
        try:
            if timeout:
                message = await asyncio.wait_for(self.message_queue.get(), timeout=timeout)
            else:
                message = await self.message_queue.get()
            return message
        except asyncio.TimeoutError:
            return None
        except Exception as e:
            logger.error("Error receiving direct message: %s", e)
            return None

    async def close(self):
        """Close the direct communication channel, and withdraw its owner's inbox if it is ours"""
        self.is_active = False
        if self.owner and _DIRECT_INBOXES.get(self.owner) is self.message_queue:
            del _DIRECT_INBOXES[self.owner]
        # Clear remaining messages
        while not self.message_queue.empty():
            try:
                self.message_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
