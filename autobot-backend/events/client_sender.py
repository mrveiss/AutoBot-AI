# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Per-client bounded send queue with its own writer task (#23255).

``LiveEventManager`` and ``EventManager`` used to ``await`` each client's send
inline, one client after another, with no timeout. One client that stopped
reading therefore stalled every later recipient of the publish and the caller
awaiting it.

A :class:`ClientSender` owns one client's delivery: ``enqueue`` is a
non-blocking ``put_nowait`` on a shared :class:`BoundedEventQueue`; a writer task drains the queue in FIFO order (so
per-client message order is kept) and bounds each send with a timeout. A client
whose queue overflows, whose send times out, or whose send raises is dropped:
the drop is counted through ``record_message_dropped`` and the owner's
``on_drop`` removes the client.

Both bounds are env-backed. The writer task is started on first ``enqueue`` and
is cancelled and awaited by :meth:`aclose` (or cancelled by :meth:`cancel` from
synchronous code), so it cannot outlive its client.
"""

import asyncio
from typing import Any, Awaitable, Callable, Optional

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import (
    DROP_REASON_CLIENT_QUEUE_FULL,
    DROP_REASON_CLIENT_SEND_TIMEOUT,
    record_message_dropped,
)

logger = get_logger(__name__)

#: Messages queued per client before the client is treated as stalled and dropped.
CLIENT_QUEUE_MAX = env_int_clamped("AUTOBOT_WS_CLIENT_QUEUE_MAX", 256, 1, 100_000)
#: Close code for a server-side drop of a stalled client: anything but 1000/4001 makes the client reconnect.
WS_CLOSE_TRY_AGAIN_LATER = 1013
#: Seconds one send may take before the client is treated as stalled and dropped.
CLIENT_SEND_TIMEOUT_S = env_float_clamped("AUTOBOT_WS_CLIENT_SEND_TIMEOUT_S", 5.0, 0.1, 300.0, positive_finite=True)

SendFn = Callable[[Any], Awaitable[None]]
DropFn = Callable[["ClientSender", str], Awaitable[None]]
PrepareFn = Callable[[Any], Awaitable[Any]]


def log_broadcast_send_failure(exc: Exception) -> None:
    """Log a failed broadcast send as lost-connection (info) or unexpected (error); the caller re-raises (#23255)."""
    if not isinstance(exc, RuntimeError):
        logger.error("Unexpected error in WebSocket broadcast: %s", exc)
    elif "websocket" in str(exc).lower() or "connection" in str(exc).lower():
        logger.info("WebSocket connection lost during broadcast: %s", exc)
    else:
        logger.error("Runtime error in WebSocket broadcast: %s", exc)


class ClientSender:
    """One client's bounded FIFO send queue and writer task."""

    def __init__(
        self,
        send: SendFn,
        *,
        namespace: str,
        failure_reason: str,
        on_drop: DropFn,
        prepare: Optional[PrepareFn] = None,
    ) -> None:
        """*prepare*, when given, turns each queued message into what is sent; ``None`` from it sends nothing.

        It runs outside the send timeout, so it bounds its own work and never raises.
        """
        self._send = send
        self._prepare = prepare
        self._namespace = namespace
        self._failure_reason = failure_reason
        self._on_drop = on_drop
        self._queue = BoundedEventQueue(CLIENT_QUEUE_MAX, drop_namespace=namespace, name="client send queue")
        self._idle = asyncio.Event()  # set while nothing is queued or in flight (drain waits on it)
        self._idle.set()
        self._task: Optional[asyncio.Task] = None
        self._closed = False

    @property
    def closed(self) -> bool:
        """True once the sender is closed or its client has been dropped."""
        return self._closed

    def enqueue(self, message: Any) -> bool:
        """Queue *message* without awaiting the network; False means the client was dropped.

        A full queue means the client is not reading: the drop is counted here
        and the caller removes the client (it must not await a network close).
        """
        if self._closed:
            return False
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="client-sender")
        try:
            self._idle.clear()
            self._queue.put_nowait(message)
        except asyncio.QueueFull:
            self._closed = True
            record_message_dropped(self._namespace, DROP_REASON_CLIENT_QUEUE_FULL)
            self.cancel()
            return False
        return True

    async def _run(self) -> None:
        """Drain the queue in order; a stalled or failing send drops the client."""
        try:
            while True:
                message = await self._queue.get()
                if self._prepare is not None:
                    message = await self._prepare(message)
                if self._prepare is None or message is not None:
                    await asyncio.wait_for(self._send(message), CLIENT_SEND_TIMEOUT_S)
                if self._queue.empty():
                    self._idle.set()
        except asyncio.TimeoutError:
            await self._fail(DROP_REASON_CLIENT_SEND_TIMEOUT)
        except Exception as exc:
            logger.debug("Client send failed: %s", exc)
            await self._fail(self._failure_reason)

    async def _fail(self, reason: str) -> None:
        """Count the drop and hand the client to the owner for removal."""
        self._closed = True
        record_message_dropped(self._namespace, reason)
        try:
            await self._on_drop(self, reason)
        except Exception as exc:
            logger.error("Removing a dropped client (%s) failed: %s", reason, exc, exc_info=True)

    async def drain(self) -> None:
        """Wait until every queued message has been handed to the socket, bounded by the send timeout.

        Returns at once when the writer is gone (it can never drain). The wait is one absolute deadline,
        re-checked after each wake-up, so a message enqueued meanwhile is waited for too. A client that does
        not drain in time is reported and left; its undelivered messages are lost.
        """
        task = self._task
        if task is None or self._closed or task.done():
            return
        deadline = asyncio.get_running_loop().time() + CLIENT_SEND_TIMEOUT_S
        while not self._idle.is_set() and not task.done() and not self._closed:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            idle = asyncio.ensure_future(self._idle.wait())  # re-armed: a new enqueue may clear the flag again
            try:
                await asyncio.wait({idle, task}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            finally:
                idle.cancel()
        if not self._idle.is_set() and not task.done():
            logger.warning(
                "Client did not drain %d queued message(s) within %ss", self._queue.qsize(), CLIENT_SEND_TIMEOUT_S
            )

    def cancel(self) -> None:
        """Stop the writer from synchronous code (never from inside the writer itself)."""
        self._closed = True
        task = self._task
        if task is None or task.done():
            return
        loop = task.get_loop()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None  # sync caller: no current task, no loop of its own
        if running is loop:
            if task is not asyncio.current_task():
                task.cancel()
            return
        try:
            loop.call_soon_threadsafe(task.cancel)  # safe whether the loop runs in another thread or starts later
        except RuntimeError:
            logger.debug("Writer loop already closed; the sender task cannot run again, nothing to cancel")

    async def aclose(self) -> None:
        """Cancel the writer and wait for it to finish."""
        self.cancel()
        task = self._task
        if task is not None and task is not asyncio.current_task():
            await asyncio.gather(task, return_exceptions=True)
