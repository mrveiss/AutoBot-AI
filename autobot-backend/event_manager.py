# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# src/event_manager.py
"""
Async event pub/sub manager for cross-component signalling.

Publishes named events to all registered async callbacks; supports
both fire-and-forget and awaitable delivery patterns.
"""

import asyncio
import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Set

from autobot_shared.async_compat import fire_and_forget, run_or_schedule
from autobot_shared.config_file_loading import SOURCE_BUILTIN_DEFAULTS, load_config_file
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import (
    DROP_NS_EVENTS,
    DROP_REASON_BROADCAST_CALLBACK_FAILED,
)
from autobot_shared.singleton_factory import lazy_singleton
from constants.path_constants import PATH
from events.client_sender import CLIENT_SEND_TIMEOUT_S, WS_CLOSE_TRY_AGAIN_LATER, ClientSender

logger = get_logger(__name__)


class EventManager:
    """Manages event publishing and subscription with WebSocket support."""

    def __init__(self):
        """Initialize event manager with empty listeners and no WebSocket callbacks."""
        self._listeners: Dict[str, list[Callable[[Dict[str, Any]], Awaitable[None]]]] = {}
        # #14814: a set, not a scalar.  This was a single callback, so each new
        # WebSocket connection overwrote the previous one and the first
        # disconnect cleared delivery for everyone still connected.
        self._websocket_broadcast_callbacks: Set[Callable[[Dict[str, Any]], Awaitable[None]]] = set()
        # #23255: one bounded queue + writer task per callback, so a stalled
        # client cannot delay the others or the publisher.
        self._senders: Dict[Callable, ClientSender] = {}
        # #23255: optional per-callback hook that closes the connection when its callback is dropped.
        self._close_hooks: Dict[Callable, Callable[..., Awaitable[None]]] = {}
        # #14814: persistence must not be a side effect of delivery.  This hook
        # fires exactly once per publish, whether zero clients or ten are
        # connected.
        self._persistence_hook: Callable[[Dict[str, Any]], Awaitable[None]] | None = None
        # #14892: set before _load_config so a caller reading them is never
        # looking at an attribute that does not exist yet.
        self.config_source: str = SOURCE_BUILTIN_DEFAULTS
        self.config_path: Path = PATH.CONFIG_DIR / "config.yaml"
        self._config = self._load_config()  # Load config on init

    @staticmethod
    def _default_config() -> Dict[str, Any]:
        """The settings in force when no config file is readable."""
        return {"agent_behavior": {"debug_mode": False}}

    def _load_config(self) -> Dict[str, Any]:
        """Load configuration from YAML file or return defaults.

        #14892 AC3: the old body returned the same dict on a miss, on a parse
        error and on a file whose ``agent_behavior`` section was absent, so an
        unread config was indistinguishable from a read one. It also returned
        ``yaml.safe_load``'s ``None`` verbatim for an empty file, which turned
        the next :meth:`_is_debug_mode` call into an ``AttributeError``.
        ``self.config_source`` now carries the fact instead.
        """
        loaded = load_config_file(PATH.CONFIG_DIR / "config.yaml", self._default_config, "event manager")
        self.config_source = loaded.source
        self.config_path = loaded.searched_path
        return loaded.values

    def _is_debug_mode(self) -> bool:
        """Check if debug mode is enabled in configuration.

        A file that loaded but carries no ``agent_behavior`` section is reported
        rather than silently answering False — that is how this setting stayed
        unreachable while ``config.yaml`` looked like it configured it.
        """
        behaviour = self._config.get("agent_behavior")
        if behaviour is None:
            logger.warning(
                "No 'agent_behavior' section in the event-manager config loaded from %s (source: %s); "
                "debug events stay off. Add 'agent_behavior.debug_mode' there to enable them.",
                self.config_path,
                self.config_source,
            )
            return False
        return bool(behaviour.get("debug_mode", False))

    def register_websocket_broadcast(
        self,
        callback: Callable[[Dict[str, Any]], Awaitable[None]],
        close: Callable[..., Awaitable[None]] | None = None,
    ) -> None:
        """Register one connection's broadcast callback.

        *close* (optional, e.g. ``WebSocket.close``) is called with a retryable code, bounded by the send
        timeout, when the callback is dropped for a full queue, a send timeout or a failure, so the client sees
        the close and reconnects (#23255).

        #14814: additive.  Every connected client keeps receiving events when
        another connects or drops; pair each call with
        :meth:`unregister_websocket_broadcast`.
        """
        if callback is None:
            raise ValueError("callback must not be None — use unregister_websocket_broadcast()")
        self._websocket_broadcast_callbacks.add(callback)
        if close is not None:
            self._close_hooks[callback] = close
        if callback not in self._senders:
            self._senders[callback] = self._new_sender(callback)

    def _new_sender(self, callback: Callable[[Dict[str, Any]], Awaitable[None]]) -> ClientSender:
        """Build the bounded sender for one connection's broadcast callback (#23255)."""

        async def on_drop(_sender: ClientSender, _reason: str) -> None:
            self._drop_callback(callback)

        return ClientSender(
            callback,
            namespace=DROP_NS_EVENTS,
            failure_reason=DROP_REASON_BROADCAST_CALLBACK_FAILED,
            on_drop=on_drop,
        )

    def unregister_websocket_broadcast(self, callback: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        """Remove one connection's broadcast callback, leaving the others intact."""
        self._websocket_broadcast_callbacks.discard(callback)
        self._close_hooks.pop(callback, None)
        sender = self._senders.pop(callback, None)
        if sender is None:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            sender.cancel()  # no loop: nothing to await on
        else:
            fire_and_forget(sender.aclose(), name="event-broadcast-sender-close")  # awaited, not just cancelled

    def _drop_callback(self, callback) -> None:
        """Unregister a stalled or failed callback and close its connection (#23255)."""
        close = self._close_hooks.get(callback)
        self.unregister_websocket_broadcast(callback)
        if close is not None:
            fire_and_forget(self._close_bounded(close), name="event-broadcast-client-close")

    @staticmethod
    async def _close_bounded(close: Callable[..., Awaitable[None]]) -> None:
        try:
            await asyncio.wait_for(close(code=WS_CLOSE_TRY_AGAIN_LATER), CLIENT_SEND_TIMEOUT_S)
        except Exception as exc:
            logger.debug("Closing a dropped broadcast client failed: %s", exc)

    async def drain(self) -> None:
        """Wait until every connection's queued events have been handed to its callback (bounded per client)."""
        await asyncio.gather(*(sender.drain() for sender in list(self._senders.values())))

    async def shutdown(self) -> None:
        """Deliver what is queued, then stop every connection's writer task (app shutdown).

        Delivery is asynchronous (``publish`` returns once the event is queued for each callback), so
        queued events are drained first, bounded per client by the send timeout; what a stalled client
        had not received by then is lost.
        """
        await self.drain()
        senders = list(self._senders.values())
        self._senders.clear()
        self._websocket_broadcast_callbacks.clear()
        self._close_hooks.clear()
        for sender in senders:
            await sender.aclose()

    def register_persistence_hook(self, hook: Callable[[Dict[str, Any]], Awaitable[None]] | None) -> None:
        """Register the single hook that durably records published events.

        #14814: chat history used to be written from inside the WebSocket
        broadcast callback, so with no client attached nothing was persisted at
        all.  Persistence now hangs here instead, decoupled from delivery.
        """
        self._persistence_hook = hook

    @property
    def websocket_broadcast_count(self) -> int:
        """Number of registered broadcast callbacks (used by tests and diagnostics)."""
        return len(self._websocket_broadcast_callbacks)

    def _broadcast_to(self, callback, event_data: Dict[str, Any]) -> None:
        """Queue for one callback without awaiting it; a stalled one is dropped, never stops the others (#23255)."""
        sender = self._senders.get(callback)
        if sender is not None and not sender.enqueue(event_data):
            logger.warning("WebSocket broadcast queue full, unregistering a stalled client")
            self._drop_callback(callback)

    async def publish(self, event_type: str, payload: Dict[str, Any]):
        """Publishes an event to all registered listeners and broadcasts
        via WebSocket.

        Broadcast delivery is asynchronous: the event is queued for each registered callback and sent
        by that callback's own writer task, so a stalled client cannot delay the others or this call.
        """
        event_data = {"type": event_type, "payload": payload}

        await self._persist(event_data)
        self._fan_out(event_data)
        self._notify_listeners(event_type, event_data)

    async def _persist(self, event_data: Dict[str, Any]) -> None:
        """#14814: persist first and exactly once; a failure must not stop delivery."""
        if self._persistence_hook is None:
            return
        try:
            await self._persistence_hook(event_data)
        except Exception as exc:
            logger.error("Event persistence hook failed: %s", exc)

    def _fan_out(self, event_data: Dict[str, Any]) -> None:
        """#14814: queue for every registered connection (iterate a copy; a stalled one is removed)."""
        for callback in list(self._websocket_broadcast_callbacks):
            self._broadcast_to(callback, event_data)

    def _notify_listeners(self, event_type: str, event_data: Dict[str, Any]) -> None:
        """Notify local listeners; async ones run without blocking the publisher."""
        for listener in self._listeners.get(event_type, ()):
            if inspect.iscoroutinefunction(listener):
                listener_name = getattr(listener, "__name__", "listener")
                fire_and_forget(listener(event_data), name=f"event-listener-{event_type}-{listener_name}")
            else:
                listener(event_data)

    async def debug_publish(self, event_type: str, payload: Dict[str, Any]):
        """Publishes an event only if debug mode is enabled."""
        if self._is_debug_mode():
            await self.publish(event_type, payload)
        else:
            logger.debug("Debug event '%s' not published (debug mode off).", event_type)

    def subscribe(self, event_type: str, listener: Callable[[Dict[str, Any]], Awaitable[None]]):
        """Subscribes a listener function to a specific event type."""
        if event_type not in self._listeners:
            self._listeners[event_type] = []
        self._listeners[event_type].append(listener)

    def unsubscribe(self, event_type: str, listener: Callable[[Dict[str, Any]], Awaitable[None]]):
        """Unsubscribes a listener function from a specific event type."""
        if event_type in self._listeners and listener in self._listeners[event_type]:
            self._listeners[event_type].remove(listener)


get_event_manager = lazy_singleton(EventManager)

if __name__ == "__main__":

    async def test_listener(event):
        """Example listener that prints received event data."""
        logger.info("Local Listener received: %s", event)

    async def main():
        """Main test function demonstrating EventManager usage."""
        get_event_manager().subscribe("task_update", test_listener)
        get_event_manager().subscribe("log_message", test_listener)

        # Simulate WebSocket broadcast callback
        async def mock_websocket_broadcast(event):
            """Mock callback that simulates WebSocket event broadcast."""
            logger.info("WebSocket Broadcast: %s", event)

        get_event_manager().register_websocket_broadcast(mock_websocket_broadcast)

        await get_event_manager().publish(
            "task_update",
            {
                "task_id": "123",
                "status": "in_progress",
                "description": "Doing something",
            },
        )
        await get_event_manager().publish("log_message", {"level": "INFO", "message": "Agent started."})
        await get_event_manager().publish(
            "task_update",
            {
                "task_id": "123",
                "status": "completed",
                "description": "Finished something",
            },
        )

        # Test debug publish
        await get_event_manager().debug_publish("debug_info", {"message": "This is a debug message."})

    run_or_schedule(main())
