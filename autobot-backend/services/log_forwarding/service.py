# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The log forwarding service: the configured destinations, and forwarding to them (#24415).

Nothing is forwarded until an administrator has saved an enabled destination with an address and started the
service (or switched auto-start on).
"""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import IO, Any, Dict, List, Optional

from autobot_shared.deployment_profile import environment_name
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_constants import TimingConstants
from services.log_forwarding import settings, store
from services.log_forwarding.base import LogDestination
from services.log_forwarding.destination_config import DestinationConfig
from services.log_forwarding.entry import ForwardedEntry
from services.log_forwarding.factory import create_destination
from services.log_forwarding.sources import LogSources
from services.log_forwarding.worker import DestinationWorker

logger = get_logger(__name__)


class ForwardingConfigError(Exception):
    """The saved settings could not be read, so they are not written over."""


class LogForwarder:
    """Main log forwarding service. One event loop owns it."""

    def __init__(self, config_path: Optional[str] = None, sources: Optional[LogSources] = None):
        self.config_path = Path(config_path) if config_path else store.default_config_path()
        self.destinations: Dict[str, LogDestination] = {}
        self.hostname = socket.gethostname()
        self.auto_start = False  # Issue #553: Auto-start on backend startup
        self.running = False
        self._wanted = False  # saved: an administrator started it and has not stopped it since
        self._sources = sources or LogSources(self.queue_log)
        self._workers: Dict[str, DestinationWorker] = {}
        self._kept: List[dict] = []  # saved entries this version cannot read, written back as they are
        self._unreadable = False
        self._read_at: Optional[tuple] = None
        self._forwarding_lock: Optional[IO] = None
        self._watch: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    def _load_destination(self, raw: dict) -> None:
        try:
            config = DestinationConfig.from_dict(raw)
        except (TypeError, ValueError, AttributeError) as exc:
            logger.error("A saved log destination cannot be read and is left as it is: %s", describe_failure(exc))
            self._kept.append(raw)
            return
        held = self.destinations.get(config.name)
        self.destinations[config.name] = held if held and held.config == config else create_destination(config)

    async def load(self) -> None:
        """Read the saved settings; a destination that did not change keeps its counters."""
        self._read_at = await asyncio.to_thread(store.saved_version, self.config_path)
        try:
            data = await asyncio.to_thread(store.read_saved, self.config_path)
        except (OSError, ValueError) as exc:
            self._unreadable = True
            logger.error("Log forwarding settings cannot be read: %s", describe_failure(exc))
            return
        self._unreadable, self._kept = False, []
        self.auto_start = bool(data.get("auto_start", False))
        self._wanted = bool(data.get("forwarding", False))
        saved = data.get("destinations", [])
        names = {raw.get("name") for raw in saved if isinstance(raw, dict)}
        self.destinations = {name: dest for name, dest in self.destinations.items() if name in names}
        for raw in saved:
            self._load_destination(raw)

    async def reload_if_changed(self) -> None:
        """Pick up what another process saved."""
        async with self._lock:
            if await asyncio.to_thread(store.saved_version, self.config_path) != self._read_at:
                await self.load()
                await self._sync_workers()

    async def save(self) -> None:
        """Write the current settings."""
        if self._unreadable:
            raise ForwardingConfigError("the saved log forwarding settings cannot be read; not writing over them")
        kept = [raw for raw in self._kept if not isinstance(raw, dict) or raw.get("name") not in self.destinations]
        data = {
            "auto_start": self.auto_start,
            "forwarding": self._wanted,
            "destinations": [dest.config.to_dict() for dest in self.destinations.values()] + kept,
        }
        await asyncio.to_thread(store.write_saved, self.config_path, data)
        self._read_at = await asyncio.to_thread(store.saved_version, self.config_path)

    async def _replace_destinations(self, destinations: Dict[str, LogDestination]) -> None:
        async with self._lock:
            before, self.destinations = self.destinations, destinations
            try:
                await self.save()
            except BaseException:
                self.destinations = before
                raise
            await self._sync_workers()

    async def add_destination(self, config: DestinationConfig) -> None:
        """Add a new log destination, or replace the one of that name."""
        await self._replace_destinations({**self.destinations, config.name: create_destination(config)})
        logger.info("Log destination saved: %s", config.name)

    async def remove_destination(self, name: str) -> bool:
        """Remove a log destination."""
        if name not in self.destinations:
            return False
        await self._replace_destinations({k: v for k, v in self.destinations.items() if k != name})
        logger.info("Log destination removed: %s", name)
        return True

    async def test_destinations(self) -> Dict[str, bool]:
        """Test connectivity to all destinations."""
        checks = [dest.health_check() for dest in self.destinations.values()]
        return dict(zip(list(self.destinations), await asyncio.gather(*checks)))

    def _forwards_to(self, dest: LogDestination) -> bool:
        return dest.config.enabled and dest.config.has_address and dest.config.applies_to_host(self.hostname)

    async def _sync_workers(self) -> None:
        """One worker for each destination that is forwarded to, while running."""
        wanted = {n: d for n, d in self.destinations.items() if self.running and self._forwards_to(d)}
        stale = [n for n, worker in self._workers.items() if wanted.get(n) is not worker.destination]
        await asyncio.gather(*(self._workers.pop(n).stop(settings.SEND_TIMEOUT_S) for n in stale))
        for name, dest in wanted.items():
            if name not in self._workers:
                self._workers[name] = DestinationWorker(dest, settings.QUEUE_SIZE)

    @property
    def queue_size(self) -> int:
        """Lines this process holds and has not sent yet."""
        return sum(worker.queue.qsize() for worker in self._workers.values())

    def queue_log(
        self,
        message: str,
        level: str = "Information",
        source: str = "AutoBot",
        properties: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Queue a log entry for forwarding; nothing is kept while the service is stopped."""
        if not self._workers:
            return
        context = {"Host": self.hostname, "Application": "AutoBot", "Environment": environment_name()}
        entry = ForwardedEntry.build(message, level, source, {**context, **(properties or {})})
        for worker in self._workers.values():
            worker.offer(entry)

    async def start(self) -> bool:
        """Forward from this process, unless nothing is configured or another process already does."""
        async with self._lock:
            if self.running:
                return True
            if not any(self._forwards_to(dest) for dest in self.destinations.values()):
                logger.warning("Log forwarding not started: no enabled destination has an address")
                return False
            self._wanted = True  # remembered, so the worker process that forwards keeps forwarding
            await self.save()
            self._forwarding_lock = await asyncio.to_thread(store.take_forwarding_lock, self.config_path)
            if self._forwarding_lock is None:
                logger.info("Log forwarding runs in another worker process")
                return False
            self.running = True
            await self._sync_workers()
            await self._sources.start()
            self.queue_log(
                "Log Forwarding Service Started",
                source="LogForwarder",
                properties={"Event": "Startup", "Destinations": list(self._workers)},
            )
            self._watch = asyncio.create_task(self._watch_saved_settings())
        logger.info("Log forwarding active with %d destination(s)", len(self._workers))
        return True

    async def _watch_saved_settings(self) -> None:
        """Apply what other worker processes save, a stop included."""
        while self.running:
            await asyncio.sleep(TimingConstants.SHORT_DELAY)
            try:
                await self.reload_if_changed()
                if not self._wanted:
                    await self.stop()
            except Exception as exc:
                logger.error("Log forwarding could not apply the saved settings: %s", describe_failure(exc))

    async def stop(self) -> None:
        """Stop forwarding in this process, sending what is queued."""
        async with self._lock:
            if not self.running:
                return
            await self._sources.stop()
            self.running = False
            await self._sync_workers()
            self._forwarding_lock.close()
            self._forwarding_lock = None
            watch, self._watch = self._watch, None
            if watch is not None and watch is not asyncio.current_task():
                watch.cancel()
        logger.info("Log forwarding stopped")

    async def request_stop(self) -> None:
        """An administrator's stop: the process that forwards sees it in the saved settings."""
        self._wanted = False
        await self.save()
        await self.stop()

    async def is_forwarding(self) -> bool:
        """True when this or another worker process forwards."""
        if self.running:
            return True
        lock = await asyncio.to_thread(store.take_forwarding_lock, self.config_path)
        if lock is None:
            return True
        lock.close()
        return False
