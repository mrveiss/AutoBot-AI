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
  admitted past the bound with a one-time warning. Also used for the terminal
  sentinel, which must reach the consumer even if the queue is full and nothing
  is reading (a blocked ``put`` in a cancelled task's ``finally`` would hang it).
"""

import asyncio
from collections import deque
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import DROP_NS_QUEUES, DROP_REASON_QUEUE_FULL, record_message_dropped

logger = get_logger(__name__)


class _Droppable:
    """Marks a queued item as evictable; unwrapped on ``get``."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value


class BoundedEventQueue(asyncio.Queue):
    """``asyncio.Queue`` whose bound has a per-item-class policy (see module docstring)."""

    # CPython's asyncio.Queue internals this subclass relies on (typeshed does not declare them).
    _queue: deque[Any]
    _unfinished_tasks: int
    _finished: asyncio.Event

    def __init__(
        self,
        maxsize: int,
        *,
        drop_namespace: str = DROP_NS_QUEUES,
        drop_reason: str = DROP_REASON_QUEUE_FULL,
        name: str = "queue",
    ) -> None:
        super().__init__(maxsize=maxsize)
        self._drop_namespace = drop_namespace
        self._drop_reason = drop_reason
        self._name = name
        self._overbound_warned = False

    def _get(self) -> Any:
        item = super()._get()
        return item.value if isinstance(item, _Droppable) else item

    def _record_drop(self) -> None:
        record_message_dropped(self._drop_namespace, self._drop_reason)

    def _evict_oldest_droppable(self) -> bool:
        """Remove the oldest droppable item, if any. The deque is the documented subclass hook."""
        for index, queued in enumerate(self._queue):
            if isinstance(queued, _Droppable):
                del self._queue[index]
                self.task_done()
                return True
        return False

    def put_droppable(self, item: Any) -> bool:
        """Queue a progress item; at the bound, evict the oldest droppable (counted). False: *item* was dropped."""
        if self.full():
            if not self._evict_oldest_droppable():
                self._record_drop()
                return False
            self._record_drop()
        self.put_nowait(_Droppable(item))
        return True

    def put_overbound(self, item: Any) -> None:
        """Queue *item* even when full (synchronous content producer, or a terminal sentinel)."""
        if self.full() and not self._overbound_warned:
            self._overbound_warned = True
            logger.warning("%s is full (max %d); admitting non-droppable items past it", self._name, self.maxsize)
        self._put(item)
        self._unfinished_tasks += 1
        self._finished.clear()
        self._wakeup_next(self._getters)  # type: ignore[attr-defined]
