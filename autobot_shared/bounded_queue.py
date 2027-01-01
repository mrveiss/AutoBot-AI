# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Bounded asyncio queue with an explicit full-queue policy per event class (#23256).

A hot-path ``asyncio.Queue()`` with no bound grows without limit when its
consumer is slower than its producer. The right behaviour on a full queue
depends on what the item is, so each producer states its class:

* **content / token data** -- ``await queue.put(item)`` (inherited): the producer
  BLOCKS until the consumer makes room. Content is never dropped.
* **progress / status data** -- ``queue.put_droppable(item)``: when full the
  OLDEST droppable item is evicted and counted through ``record_message_dropped``;
  queued content is never evicted (if only content is queued, the newcomer is the
  one dropped, and counted).
* **content from a synchronous producer** (a callback that cannot ``await``) --
  ``queue.put_overbound(item)``: it can neither block nor be dropped, so it is
  admitted past the bound with a warning once per over-bound episode (re-armed when the queue
  drains below the bound).
* **a terminal item** (end sentinel, final error or cancel notice) -- ``queue.put_terminal(item)``:
  admitted past the bound with no warning. It must reach the consumer even if the queue is full and
  nothing is reading (a blocked ``put`` in a cancelled task's ``finally`` would hang it), and a producer
  emits at most one or two, so it cannot grow the queue (#23269).

The queue is self-contained (a ``deque`` plus futures for waiting getters and
putters); it uses no private ``asyncio.Queue`` attributes. Over-bound content
is legal state: every bound check is ``len >= maxsize``, so a queue above its
bound simply has no room until it drains below it.
"""

import asyncio
import itertools
import logging
from collections import deque
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, rearm_once
from autobot_shared.monitoring.metrics.websocket import DROP_NS_QUEUES, DROP_REASON_QUEUE_FULL, record_message_dropped

logger = get_logger(__name__)

#: Unique per queue instance for the life of the process (``id()`` is reused after GC).
_QUEUE_SEQ = itertools.count()

#: Terminal admissions past the bound per episode beyond which a producer is not "at most one or two": warn (#23269).
TERMINAL_OVERBOUND_WARN_AFTER = 4


class BoundedEventQueue:
    """FIFO queue whose bound has a per-item-class policy (see module docstring)."""

    def __init__(
        self,
        maxsize: int,
        *,
        drop_namespace: str = DROP_NS_QUEUES,
        drop_reason: str = DROP_REASON_QUEUE_FULL,
        name: str = "queue",
    ) -> None:
        self._maxsize = maxsize
        self._drop_namespace = drop_namespace
        self._drop_reason = drop_reason
        self._name = name
        self._items: deque[tuple[bool, Any]] = deque()  # (droppable, value), oldest first
        self._getters: deque[asyncio.Future] = deque()
        self._putters: deque[asyncio.Future] = deque()
        self._overbound_key = f"overbound:{self._name}:{next(_QUEUE_SEQ)}"
        self._overbound_active = False
        self._terminal_key = f"terminal-overbound:{self._name}:{next(_QUEUE_SEQ)}"
        self._terminal_overbound = 0  # terminal items admitted past the bound since the queue was last below it

    @property
    def maxsize(self) -> int:
        """The bound; over-bound admissions may exceed it."""
        return self._maxsize

    @property
    def waiting_putters(self) -> int:
        """Producers currently parked waiting for room (read-only; for observers and tests)."""
        return sum(not f.done() for f in self._putters)

    def qsize(self) -> int:
        """Items currently queued."""
        return len(self._items)

    def empty(self) -> bool:
        """True when nothing is queued."""
        return not self._items

    def ends_with(self, item: Any) -> bool:
        """True when the newest queued item IS *item*: an identity check, meant for singleton sentinels such as None."""
        return bool(self._items) and self._items[-1][1] is item

    def full(self) -> bool:
        """True when there is no room for a bounded put."""
        return len(self._items) >= self._maxsize

    @staticmethod
    def _wake(waiters: "deque[asyncio.Future]") -> None:
        """Resolve the first waiter that is still waiting."""
        while waiters:
            waiter = waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                return

    async def _wait(self, waiters: "deque[asyncio.Future]") -> None:
        waiter = asyncio.get_running_loop().create_future()
        waiters.append(waiter)
        try:
            await waiter
        except asyncio.CancelledError:
            if waiter in waiters:
                waiters.remove(waiter)
            if not waiter.cancelled():
                self._wake(waiters)  # this waiter consumed a wake-up it will not use: pass it on
            raise

    def _append(self, droppable: bool, item: Any) -> None:
        self._items.append((droppable, item))
        self._wake(self._getters)

    async def put(self, item: Any) -> None:
        """Queue content; BLOCKS the producer while the queue is at its bound."""
        while self.full():
            await self._wait(self._putters)
        self._append(False, item)

    def _record_drop(self) -> None:
        record_message_dropped(self._drop_namespace, self._drop_reason)

    def _evict_oldest_droppable(self) -> bool:
        for index, (droppable, _) in enumerate(self._items):
            if droppable:
                del self._items[index]
                return True
        return False

    def put_droppable(self, item: Any) -> bool:
        """Queue a progress item, evicting the oldest droppables (counted) until there is room.

        Queued content is never evicted: when no droppable can be evicted the arrival is the one
        dropped (counted) and False is returned. Never raises, whatever the over-bound state.
        """
        while self.full():
            self._record_drop()
            if not self._evict_oldest_droppable():
                return False
            self._rearm_overbound_warning()
        self._append(True, item)
        return True

    def put_nowait(self, item: Any) -> None:
        """Queue content without waiting; ``asyncio.QueueFull`` when at the bound (caller decides the policy)."""
        if self.full():
            raise asyncio.QueueFull
        self._append(False, item)

    def _rearm_overbound_warning(self) -> None:
        """Once the queue is back below its bound, the next over-bound episode warns again."""
        if self._overbound_active and not self.full():
            self._overbound_active = False
            rearm_once(logger.name, self._overbound_key)
        if self._terminal_overbound and not self.full():
            self._terminal_overbound = 0
            rearm_once(logger.name, self._terminal_key)

    def put_overbound(self, item: Any) -> None:
        """Queue *item* even when full: content from a synchronous producer (a terminal item uses put_terminal).

        Stays by design for the event fan-out (``events/subscriber_fanout.py``), whose content can be produced
        without awaiting. In the chat turn queue content blocks at the bound (#23269); only the withheld-content
        notices use it there, one per source kind and reason in a turn (#17820).
        """
        if self.full():
            self._overbound_active = True
            # One line per episode (log_once, re-armed above); flood_exempt because the episode gate
            # IS the rate limit and the flood filter would otherwise swallow the next episode's line.
            log_once(
                logger,
                logging.WARNING,
                self._overbound_key,
                "%s is full (max %d); admitting non-droppable items past it",
                self._name,
                self._maxsize,
                extra={"flood_exempt": True},
            )
        self._append(False, item)

    def put_terminal(self, item: Any) -> None:
        """Queue a turn-ending item (end sentinel, final error or cancel notice) even when full, without a warning.

        A producer emits at most one or two of these in its lifetime, so admitting them past the bound cannot grow
        the queue without limit; the over-bound warning is for producers that can (:meth:`put_overbound`). The
        promise is enforced: more than ``TERMINAL_OVERBOUND_WARN_AFTER`` admissions past the bound in one episode
        log one warning, naming a producer that is not terminal-only (#23269). The threshold assumes at most that
        many terminal producers share one queue: ``api/chat_compare.py`` sends one end sentinel per model, so a
        comparison of more models than that, on a full queue, logs this warning once without a faulty producer.
        """
        if self.full():
            self._terminal_overbound += 1
            if self._terminal_overbound > TERMINAL_OVERBOUND_WARN_AFTER:
                self._warn_terminal_overbound()
        self._append(False, item)

    def _warn_terminal_overbound(self) -> None:
        log_once(
            logger,
            logging.WARNING,
            self._terminal_key,
            "%s admitted %d terminal items past its bound (max %d): a producer is repeating put_terminal",
            self._name,
            self._terminal_overbound,
            self._maxsize,
            extra={"flood_exempt": True},
        )

    def _pop(self) -> Any:
        _, item = self._items.popleft()
        self._rearm_overbound_warning()
        if not self.full():
            self._wake(self._putters)
        return item

    def get_nowait(self) -> Any:
        """Remove and return the oldest item; ``asyncio.QueueEmpty`` when there is none."""
        if not self._items:
            raise asyncio.QueueEmpty
        return self._pop()

    async def get(self) -> Any:
        """Remove and return the oldest item, waiting for one."""
        while not self._items:
            await self._wait(self._getters)
        return self._pop()
