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
import contextlib
import math
import socket
import time
from pathlib import Path
from typing import IO, Any, Callable, Dict, Optional, Tuple

from autobot_shared.deployment_profile import environment_name
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_constants import TimingConstants
from services.log_forwarding import settings, status, store
from services.log_forwarding.base import LogDestination
from services.log_forwarding.changes import parsed_destination
from services.log_forwarding.destination_config import DestinationConfig
from services.log_forwarding.entry import ForwardedEntry
from services.log_forwarding.factory import create_destination
from services.log_forwarding.sources import LogSources
from services.log_forwarding.worker import DestinationWorker

logger = get_logger(__name__)

_NOT_READ: tuple = ()  # no version of the saved file is taken over: it is read again


def _order_of(data: Dict[str, Any]) -> int:
    """How many times Start or Stop was saved: says whether one came after another."""
    order = data.get("order", 0)
    return order if isinstance(order, int) else 0


def _set_forwarding(data: Dict[str, Any], wanted: bool) -> None:
    data["forwarding"], data["order"] = wanted, _order_of(data) + 1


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
        self._read_at: Optional[tuple] = _NOT_READ
        self._read_failed = False
        self._unsaved_stop: Optional[float] = None  # the order at which a stop could not be saved
        self._decide_failed = False
        self._published: Optional[tuple] = None
        self._published_at = 0.0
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
        version: Optional[tuple] = _NOT_READ
        try:
            version = await asyncio.to_thread(store.saved_version, self.config_path)
            if version == self._read_at:
                return
            data = await asyncio.to_thread(store.read_saved, self.config_path)
        except (OSError, ValueError) as exc:
            self._wanted = False  # whether it was stopped cannot be known, so nothing is sent
            if not self._read_failed:
                logger.error("Log forwarding settings cannot be read, not forwarding: %s", describe_failure(exc))
            self._read_failed = True
            if isinstance(exc, OSError):
                version = _NOT_READ  # the file can become readable without changing
        else:
            self._read_failed = False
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

    def _has_usable(self, data: Dict[str, Any]) -> bool:
        """Whether a saved destination could take a line on this host, whose file this is."""
        return any(
            (config := parsed_destination(raw)) is not None and config.usable_on(self.hostname)
            for raw in data.get("destinations", [])
        )

    async def _edit_destinations(self, name: str, edit: Callable[[Dict[str, Any]], bool]) -> Optional[bool]:
        """Save ``edit``; None when it changed nothing, else whether it switched forwarding off.

        Taking the last usable destination away is a stop: saving one later must not send by itself.
        """
        switched_off = False

        def _edit(data: Dict[str, Any]) -> bool:
            nonlocal switched_off
            before = self._has_usable(data)
            if not edit(data):
                return False
            switched_off = bool(data.get("forwarding")) and before and not self._has_usable(data)
            if switched_off:
                _set_forwarding(data, False)
            return True

        if not await self._change(_edit):
            return None
        try:
            await asyncio.to_thread(status.forget_status, self.config_path, name)
        except Exception as exc:  # the settings are saved: an old status entry must not fail the answer
            logger.warning("Log forwarding could not drop an old status entry: %s", describe_failure(exc))
        return switched_off

    async def save_destination(
        self, name: str, build: Callable[[Optional[DestinationConfig]], DestinationConfig]
    ) -> bool:
        """Store what ``build`` makes of the saved destination ``name`` (None when new); it may raise to refuse.

        True when this switched forwarding off.
        """

        def _put(data: Dict[str, Any]) -> bool:
            saved = data.setdefault("destinations", [])
            at = next((i for i, raw in enumerate(saved) if isinstance(raw, dict) and raw.get("name") == name), None)
            config = build(None if at is None else parsed_destination(saved[at])).to_dict()
            if at is None:
                saved.append(config)
            else:
                saved[at] = config
            return True

        switched_off = await self._edit_destinations(name, _put)
        logger.info("Log destination saved: %s", name)
        return bool(switched_off)

    async def remove_destination(self, name: str) -> Optional[bool]:
        """Remove a log destination; None when there is none, else whether this switched forwarding off."""

        def _drop(data: Dict[str, Any]) -> bool:
            saved = data.get("destinations", [])
            data["destinations"] = [r for r in saved if not (isinstance(r, dict) and r.get("name") == name)]
            return len(data["destinations"]) != len(saved)

        switched_off = await self._edit_destinations(name, _drop)
        if switched_off is not None:
            logger.info("Log destination removed: %s", name)
        return switched_off

    def _decided(self, data: Dict[str, Any]) -> None:
        """Note that for this start of the service the saved state says what is wanted."""
        if self._service_start is not None:
            data["decided_for"] = self._service_start

    async def set_auto_start(self, enabled: bool) -> None:
        def _set(data: Dict[str, Any]) -> None:
            data["auto_start"] = enabled
            self._decided(data)

        await self._change(_set)

    async def test_destinations(self, only: Optional[str] = None) -> Dict[str, bool]:
        """Test connectivity to all destinations, or to ``only``, and tell the other processes the results."""
        destinations = {n: d for n, d in self.destinations.items() if only in (None, n)}
        checks = await asyncio.gather(*(dest.health_check() for dest in destinations.values()))
        results = {name: dest.health for name, dest in destinations.items()}
        try:
            await asyncio.to_thread(status.write_tests, self.config_path, results)
        except OSError as exc:
            logger.warning("Log forwarding could not note a test result: %s", describe_failure(exc))
        return dict(zip(destinations, checks))

    def _live(self) -> Dict[str, Any]:
        return {
            name: {**dest.health, "sent_count": dest.stats["sent_count"], "failed_count": dest.stats["failed_count"]}
            for name, dest in self.destinations.items()
        }

    async def views(self) -> Tuple[Dict[str, Dict[str, Any]], int]:
        """Each destination's numbers and the queue size: those of the forwarding process, whoever is asked.

        With nobody forwarding there are no counters, and health is what a test last showed.
        """
        stored = await asyncio.to_thread(status.read_status, self.config_path)
        if self.running:
            live, queued = self._live(), self.queue_size
        elif await self.is_forwarding():
            live, queued = stored.get("live", {}), stored.get("queue_size", 0)
        else:
            live, queued = {}, 0
        tests = stored.get("tests", {})
        shown = {name: status.shown_numbers(live.get(name), tests.get(name)) for name in self.destinations}
        for name, dest in self.destinations.items():
            if problem := dest.config.problem:
                shown[name].update(healthy=False, last_error=problem)
        return shown, queued

    async def _publish(self) -> None:
        """Write the numbers for the other processes, when they changed and not more often than every few seconds."""
        if not self.running or time.monotonic() - self._published_at < TimingConstants.MEDIUM_DELAY:
            return
        snapshot = (self._live(), self.queue_size)
        if snapshot == self._published:
            return
        try:
            await asyncio.to_thread(status.write_live, self.config_path, *snapshot)
        except OSError as exc:
            logger.debug("Log forwarding could not write its status: %s", describe_failure(exc))
            return
        self._published, self._published_at = snapshot, time.monotonic()

    def _to_forward(self) -> bool:
        """True when what was last read says to forward from this host."""
        return self._wanted and any(dest.config.usable_on(self.hostname) for dest in self.destinations.values())

    async def _sync_workers(self) -> None:
        """One worker for each destination that is forwarded to, while running."""
        wanted = {n: d for n, d in self.destinations.items() if self.running and d.config.usable_on(self.hostname)}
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
        if self._forwarding_lock is None:
            self._forwarding_lock = await asyncio.to_thread(store.take_forwarding_lock, self.config_path)
        if self._forwarding_lock is None:
            return  # another process forwards; the next tick asks again
        await self._reload_if_changed()  # what was saved before the lock was ours
        if not self._to_forward():
            self._release()
            return
        self.running = True
        self._published, self._published_at = None, 0.0
        try:
            await self._sync_workers()
            await self._sources.start()
        except BaseException:
            await self._stop_locked()  # give the lock up: a process that cannot read must not hold it
            raise
        properties = {"Event": "Startup", "Destinations": list(self._workers)}
        self.queue_log("Log Forwarding Service Started", source="LogForwarder", properties=properties)
        logger.info("Log forwarding active with %d destination(s)", len(self._workers))

    async def _halt_locked(self) -> None:
        """Send no more from this process; the forwarding lock stays as it is."""
        if not self.running:
            return
        try:
            await self._sources.stop()
            self.running = False
            await self._sync_workers()
        finally:
            self.running = False
        logger.info("Log forwarding stopped")

    def _release(self) -> None:
        if self._forwarding_lock is not None:
            self._forwarding_lock.close()
            self._forwarding_lock = None

    async def _stop_locked(self) -> None:
        try:
            await self._halt_locked()
        finally:
            self._release()

    async def _hold_lock(self) -> None:
        """While a stop is unsaved: take the forwarding lock when it is free, so that no other process takes over."""
        if self._forwarding_lock is None:
            with contextlib.suppress(OSError):
                self._forwarding_lock = await asyncio.to_thread(store.take_forwarding_lock, self.config_path)

    async def _retry_stop(self) -> bool:
        """Save a stop that could not be saved, unless a later Start or Stop was; False while it still cannot."""
        order = self._unsaved_stop

        def _stop(data: Dict[str, Any]) -> bool:
            if _order_of(data) > order:
                return False
            _set_forwarding(data, False)
            self._decided(data)
            return True

        try:
            await asyncio.to_thread(store.update_saved, self.config_path, _stop)
        except (OSError, ValueError):
            return False
        self._unsaved_stop = None
        self._release()
        return True

    async def _decide_for_this_start(self) -> None:
        """Once for each start of the service, not of a worker: forwarding is wanted when auto-start is on."""
        if self._start_decided:
            return

        def _decide(data: Dict[str, Any]) -> bool:
            if data.get("decided_for") == self._service_start:
                return False
            data["forwarding"] = bool(data.get("auto_start", False))
            self._decided(data)
            return True

        await asyncio.to_thread(store.update_saved, self.config_path, _decide)
        self._start_decided = True

    async def tick(self) -> None:
        """Bring this process in line with the saved state: take over, stop, or change destinations."""
        async with self._lock:
            if self._unsaved_stop is not None and not await self._retry_stop():
                await self._hold_lock()
                return  # so that no other process takes over what was stopped
            try:
                await self._decide_for_this_start()
            except (OSError, ValueError) as exc:
                self._wanted, self._read_at = False, _NOT_READ
                if not self._decide_failed:
                    logger.error("Log forwarding cannot save what this start wants: %s", describe_failure(exc))
                self._decide_failed = True
            else:
                self._decide_failed = False
                await self._reload_if_changed()
            if self._to_forward():
                if not self.running:
                    await self._start_locked()
                await self._sync_workers()
                await self._publish()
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
            if wanted and not self._has_usable(data):
                return False
            _set_forwarding(data, wanted)
            self._decided(data)
            return True

        return _set

    async def request_start(self) -> bool:
        """An administrator's start; False, with nothing changed, when no destination could take a line."""
        if not await self._change(self._set_wanted(True)):
            return False
        self._unsaved_stop = None
        await self.tick()
        return True

    async def request_stop(self) -> bool:
        """An administrator's stop: here at once, elsewhere at the next tick. False when it could not be saved.

        Unsaved, this process holds the forwarding lock as soon as it is free, so that none takes over, and tries
        the save again at each tick. Another process that holds the lock goes on until then. All of this lasts
        only as long as this process: if it ends before the save, the saved state still says on.
        """
        async with self._lock:
            self._wanted = False
            await self._halt_locked()
            # The order this stop follows. Unread, it gives way to no saved order.
            order: float = math.inf
            with contextlib.suppress(OSError, ValueError):
                order = _order_of(await asyncio.to_thread(store.read_saved, self.config_path))
            try:
                await asyncio.to_thread(store.update_saved, self.config_path, self._set_wanted(False))
            except (OSError, ValueError) as exc:
                logger.error("Log forwarding stop could not be saved: %s", describe_failure(exc))
                self._unsaved_stop = order
                await self._hold_lock()
                return False
            self._unsaved_stop = None
            self._release()
            await self._reload_if_changed()
        return True

    async def is_forwarding(self) -> bool:
        """True when forwarding is wanted and a process, this or another, does it."""
        try:
            return await asyncio.to_thread(store.is_forwarding, self.config_path)
        except (OSError, ValueError):
            return self.running
