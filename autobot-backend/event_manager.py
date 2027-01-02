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

import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict

from autobot_shared.async_compat import fire_and_forget, run_or_schedule
from autobot_shared.config_file_loading import SOURCE_BUILTIN_DEFAULTS, load_config_file
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from constants.path_constants import PATH

logger = get_logger(__name__)


class EventManager:
    """Manages in-process event publishing and subscription."""

    def __init__(self):
        """Initialize event manager with empty listeners and no persistence hook."""
        self._listeners: Dict[str, list[Callable[[Dict[str, Any]], Awaitable[None]]]] = {}
        # #14814: persistence must not be a side effect of delivery.  This hook
        # fires exactly once per publish.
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

    def register_persistence_hook(self, hook: Callable[[Dict[str, Any]], Awaitable[None]] | None) -> None:
        """Register the single hook that durably records published events.

        #14814: chat history used to be written from inside the WebSocket
        broadcast callback, so with no client attached nothing was persisted at
        all.  Persistence now hangs here instead, decoupled from delivery.
        """
        self._persistence_hook = hook

    async def publish(self, event_type: str, payload: Dict[str, Any]):
        """Persist the event, then notify the in-process listeners.

        Clients are not served here: ``EventBus.publish`` sends the event to its channel (#14822).
        """
        event_data = {"type": event_type, "payload": payload}

        await self._persist(event_data)
        self._notify_listeners(event_type, event_data)

    async def _persist(self, event_data: Dict[str, Any]) -> None:
        """#14814: persist first and exactly once; a failure must not stop delivery."""
        if self._persistence_hook is None:
            return
        try:
            await self._persistence_hook(event_data)
        except Exception as exc:
            logger.error("Event persistence hook failed: %s", exc)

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
