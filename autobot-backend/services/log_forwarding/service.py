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
from typing import IO, Any, Callable, Dict, Optional

from autobot_shared.deployment_profile import environment_name
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_constants import TimingConstants
from services.log_forwarding import settings, store
from services.log_forwarding.base import LogDestination
from services.log_forwarding.changes import parsed_destination
from services.log_forwarding.destination_config import DestinationConfig
from services.log_forwarding.entry import ForwardedEntry
from services.log_forwarding.factory import create_destination
from services.log_forwarding.sources import LogSources
from services.log_forwarding.worker import DestinationWorker

logger = get_logger(__name__)


class LogForwarder:
    """Main log forwarding service. One event loop owns it; the saved file is what all processes agree on."""

    def __init__(
        self,
        config_path: Optional[str] = None,
        sources: Optional[LogSources] = None,
        service_start: Optional[str] = None,
    ):
        self.config_path = Path(config_path) if config_path else store.default_config_path()
        self.destinations: Dict[str, LogDestination] = {}
        self.hostname = socket.gethostname()
        self.auto_start = False  # Issue #553: Auto-start after a start of the service
        self.running = False  # this process forwards
        self._wanted = False  # saved: started, and not stopped since
        self._service_start = service_start  # None: not a backend worker, so auto-start is not its business
        self._start_decided = service_start is None
        self._sources = sources or LogSources(self.queue_log)
        self._workers: Dict[str, DestinationWorker] = {}
        self._read_at: Optional[tuple] = None
        self._forwarding_lock: Optional[IO] = None
        self._supervisor: Optional[asyncio.Task] = None
        self._closing = asyncio.Event()
        self._lock = asyncio.Lock()

    def _apply(self, data: Dict[str, Any]) -> None:
        self.auto_start = bool(data.get("auto_start", False))
        self._wanted = bool(data.get("forwarding", False))
        destinations = {}
        for raw in data.get("destinations", []):
            if (config := parsed_destination(raw)) is None:
                logger.error("A saved log destination cannot be read; it is left as it is")
                continue
            held = self.destinations.get(config.name)  # unchanged: its counters and health stay
            destinations[config.name] = held if held and held.config == config else create_destination(config)
        self.destinations = destinations

    async def _reload_if_changed(self) -> None:
        version = await asyncio.to_thread(store.saved_version, self.config_path)
        if version == self._read_at:
            return
        try:
            data = await asyncio.to_thread(store.read_saved, self.config_path)
        except (OSError, ValueError) as exc:
            self._wanted = False  # whether it was stopped cannot be known, so nothing is sent
            logger.error("Log forwarding settings cannot be read, not forwarding: %s", describe_failure(exc))
        else:
            self._apply(data)
        self._read_at = version  # taken before the read: a write during it is read again

    async def refresh(self) -> None:
        """Pick up what any process saved."""
        async with self._lock:
            await self._reload_if_changed()
            await self._sync_workers()

    async def _change(self, change: Callable[[Dict[str, Any]], Any]) -> Any:
        """One locked read, change and write of the saved file; then this process takes it over."""
        async with self._lock:
            result = await asyncio.to_thread(store.update_saved, self.config_path, change)
            await self._reload_if_changed()
            await self._sync_workers()
        return result

    async def save_destination(
        self, name: str, build: Callable[[Optional[DestinationConfig]], DestinationConfig]
    ) -> None:
        """Store what ``build`` makes of the saved destination ``name`` (None when new); it may raise to refuse."""

        def _put(data: Dict[str, Any]) -> None:
            saved = data.setdefault("destinations", [])
            at = next((i for i, raw in enumerate(saved) if isinstance(raw, dict) and raw.get("name") == name), None)
            config = build(None if at is None else parsed_destination(saved[at])).to_dict()
            if at is None:
                saved.append(config)
            else:
                saved[at] = config

        await self._change(_put)
        logger.info("Log destination saved: %s", name)

    async def remove_destination(self, name: str) -> bool:
        """Remove a log destination."""

        def _drop(data: Dict[str, Any]) -> bool:
            saved = data.get("destinations", [])
            data["destinations"] = [r for r in saved if not (isinstance(r, dict) and r.get("name") == name)]
            return len(data["destinations"]) != len(saved)

        removed = await self._change(_drop)
        if removed:
            logger.info("Log destination removed: %s", name)
        return removed

    def _decided(self, data: Dict[str, Any]) -> None:
        """Note that for this start of the service the saved state says what is wanted."""
        if self._service_start is not None:
            data["decided_for"] = self._service_start

    async def set_auto_start(self, enabled: bool) -> None:
        def _set(data: Dict[str, Any]) -> None:
            data["auto_start"] = enabled
            self._decided(data)

        await self._change(_set)

    async def test_destinations(self) -> Dict[str, bool]:
        """Test connectivity to all destinations."""
        destinations = dict(self.destinations)
        checks = await asyncio.gather(*(dest.health_check() for dest in destinations.values()))
        return dict(zip(destinations, checks))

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

    async def _start_locked(self) -> None:
        self._forwarding_lock = await asyncio.to_thread(store.take_forwarding_lock, self.config_path)
        if self._forwarding_lock is None:
            return  # another process forwards; the next tick asks again
        self.running = True
        try:
            await self._sync_workers()
            await self._sources.start()
        except BaseException:
            await self._stop_locked()  # give the lock up: a process that cannot read must not hold it
            raise
        properties = {"Event": "Startup", "Destinations": list(self._workers)}
        self.queue_log("Log Forwarding Service Started", source="LogForwarder", properties=properties)
        logger.info("Log forwarding active with %d destination(s)", len(self._workers))

    async def _stop_locked(self) -> None:
        if not self.running:
            return
        try:
            await self._sources.stop()
            self.running = False
            await self._sync_workers()
        finally:
            self.running = False
            self._forwarding_lock.close()
            self._forwarding_lock = None
        logger.info("Log forwarding stopped")

    async def _decide_for_this_start(self) -> None:
        """Once for each start of the service, not of a worker: forwarding is wanted when auto-start is on."""
        if self._start_decided:
            return

        def _decide(data: Dict[str, Any]) -> bool:
            if not data or data.get("decided_for") == self._service_start:
                return False
            data["forwarding"] = bool(data.get("auto_start", False))
            self._decided(data)
            return True

        await asyncio.to_thread(store.update_saved, self.config_path, _decide)
        self._start_decided = True

    async def tick(self) -> None:
        """Bring this process in line with the saved state: take over, stop, or change destinations."""
        async with self._lock:
            try:
                await self._decide_for_this_start()
            except (OSError, ValueError) as exc:
                self._wanted, self._read_at = False, None
                logger.debug("Log forwarding cannot decide auto-start yet: %s", describe_failure(exc))
            else:
                await self._reload_if_changed()
            if self._wanted and any(self._forwards_to(dest) for dest in self.destinations.values()):
                if not self.running:
                    await self._start_locked()
                await self._sync_workers()
            else:
                await self._stop_locked()

    async def _supervise(self) -> None:
        failure = ""
        while not self._closing.is_set():
            try:
                await self.tick()
                failure = ""
            except Exception as exc:
                if failure != (failure := describe_failure(exc)):  # told once, not twice a second
                    logger.error("Log forwarding could not follow the saved settings: %s", failure)
            try:
                await asyncio.wait_for(self._closing.wait(), TimingConstants.SHORT_DELAY)
            except TimeoutError:
                pass

    def supervise(self) -> None:
        """Keep ticking in the background until ``close``."""
        if self._supervisor is None:
            self._closing.clear()
            self._supervisor = asyncio.create_task(self._supervise())

    async def close(self) -> None:
        """This process is going away: stop here, and leave what is wanted as it is."""
        self._closing.set()
        if self._supervisor is not None:
            await asyncio.gather(self._supervisor, return_exceptions=True)
            self._supervisor = None
        async with self._lock:
            await self._stop_locked()

    def _set_wanted(self, wanted: bool) -> Callable[[Dict[str, Any]], bool]:
        def _set(data: Dict[str, Any]) -> bool:
            if wanted and not any(
                (config := parsed_destination(raw)) is not None
                and config.enabled
                and config.has_address
                and config.applies_to_host(self.hostname)
                for raw in data.get("destinations", [])
            ):
                return False
            data["forwarding"] = wanted
            self._decided(data)
            return True

        return _set

    async def request_start(self) -> bool:
        """An administrator's start; False, with nothing changed, when no destination could take a line."""
        if not await self._change(self._set_wanted(True)):
            return False
        await self.tick()
        return True

    async def request_stop(self) -> bool:
        """An administrator's stop: here at once, elsewhere at the next tick. False when it could not be saved."""
        async with self._lock:
            self._wanted = False
            await self._stop_locked()
            try:
                await asyncio.to_thread(store.update_saved, self.config_path, self._set_wanted(False))
            except (OSError, ValueError) as exc:
                logger.error("Log forwarding stop could not be saved: %s", describe_failure(exc))
                return False
            await self._reload_if_changed()
        return True

    async def is_forwarding(self) -> bool:
        """True when forwarding is wanted and a process, this or another, does it."""
        try:
            return await asyncio.to_thread(store.is_forwarding, self.config_path)
        except (OSError, ValueError):
            return self.running
