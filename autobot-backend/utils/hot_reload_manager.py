#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Hot Reload Manager for AutoBot Development
Picks up changed chat workflow modules by scheduling a backend restart (#22946): nothing is re-imported in a
running worker, so every worker loads each module exactly once.
"""

import asyncio
import concurrent.futures
import fcntl
import importlib
import os
import time
from pathlib import Path
from typing import Any, Dict, Set

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from autobot_shared.async_compat import fire_and_forget_threadsafe
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root, shared_cache_path
from autobot_shared.ssot_config import config
from services.backend_restart import BackendRestart, schedule_backend_restart

logger = get_logger(__name__)

# Issue #380: Module-level constants to avoid repeated Path computation
_PROJECT_ROOT = project_root()  # #18101: the canonical resolver, not a depth
_SRC_ROOT = _PROJECT_ROOT / "autobot-backend"  # the backend root (historically src/)


class HotReloadDisabled(RuntimeError):
    """The file watcher is development tooling and is refused unless explicitly enabled (#22946)."""


class HotReloadOwnedElsewhere(RuntimeError):
    """Another worker already owns the watcher: one observer per checkout, so this worker starts none (#22946)."""


def hot_reload_allowed() -> bool:
    """True only when ``AUTOBOT_HOT_RELOAD`` AND ``AUTOBOT_DEBUG_MODE`` are on; both default off.

    A watched save schedules a backend restart, which must never happen in production.
    """
    return bool(config.feature.hot_reload and config.feature.debug_mode)


class ModuleReloadHandler(FileSystemEventHandler):
    """File system event handler for module reloading"""

    def __init__(self, reload_manager: "HotReloadManager"):
        """Initialize handler with reload manager and debounce settings."""
        self.reload_manager = reload_manager
        self.last_reload_time = {}
        self.reload_debounce = 1.0  # 1 second debounce

    def on_modified(self, event):
        """Handle file modification events"""
        if event.is_directory:
            return

        file_path = Path(event.src_path)

        # Only process Python files
        if file_path.suffix != ".py":
            return

        # Debounce rapid file changes
        now = time.time()
        last_seen = self.last_reload_time.get(file_path)
        if last_seen is not None and now - last_seen < self.reload_debounce:
            return

        # #15636: on_modified runs on the watchdog Observer thread, which has no
        # running event loop, so ``asyncio.create_task`` raised RuntimeError on
        # every .py modification and the hot-reload path never fired at all. The
        # debounce stamp is written only once the hand-off has scheduled the
        # coroutine, so a failed dispatch is not swallowed as a duplicate.
        if self.reload_manager.dispatch_file_change(file_path) is None:
            return

        self.last_reload_time[file_path] = now


class HotReloadManager:
    """
    Manager for hot reloading Python modules during development
    Specifically designed for chat workflow components
    """

    def __init__(self):
        """Initialize hot reload manager with module tracking structures."""
        self.watched_modules: Dict[str, Any] = {}
        self.observer: Observer | None = None
        self.watched_paths: Set[Path] = set()
        self.reload_lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()  # serialises start(): a boot start and a /start request never overlap
        # The loop ``start()`` ran on; the Observer thread hands work back to it
        # because it cannot schedule onto a loop it does not run (#15636).
        self._loop: asyncio.AbstractEventLoop | None = None

        # Chat workflow specific modules to watch.
        # Note: Obsolete modules removed in Issue #567 archive cleanup.
        # These names are passed to importlib.import_module()/sys.modules, so
        # they must be real importable paths. "src.async_chat_workflow" was a
        # leftover from the old src/ layout -- src/async_chat_workflow.py does
        # not exist, so the entry never matched and this module has silently
        # never been hot-reloadable. The failure surfaces only as a
        # "Module ... not registered" warning at reload time, never at startup.
        self.chat_workflow_modules = [
            "async_chat_workflow",
        ]

    async def start(self) -> None:
        """Start the hot reload manager; refused (HotReloadDisabled) unless development settings allow it."""
        if not hot_reload_allowed():
            raise HotReloadDisabled("Hot reload is development-only: set AUTOBOT_HOT_RELOAD and AUTOBOT_DEBUG_MODE")
        async with self._start_lock:
            if self.observer is not None and self.observer.is_alive():
                return  # already running: a second start must not orphan the first observer (#22946)
            if not _claim_watcher():
                raise HotReloadOwnedElsewhere("Another worker owns the hot reload watcher; this worker starts none")
            await self._start_observer()

    async def _start_observer(self) -> None:
        """Create, schedule and start the observer; failures are logged, never raised."""
        try:
            self._loop = asyncio.get_running_loop()
            self.observer = Observer()
            handler = ModuleReloadHandler(self)

            # Watch the src directory for changes
            self.observer.schedule(handler, str(_SRC_ROOT), recursive=True)
            self.watched_paths.add(_SRC_ROOT)

            # Watch backend/api directory for API changes
            api_path = _PROJECT_ROOT / "backend" / "api"
            # Issue #358 - avoid blocking
            if await asyncio.to_thread(api_path.exists):
                self.observer.schedule(handler, str(api_path), recursive=True)
                self.watched_paths.add(api_path)

            self.observer.start()
            logger.info(f"Hot reload manager started, watching {len(self.watched_paths)} paths")

        except Exception as e:
            logger.error("Failed to start hot reload manager: %s", e)

    async def stop(self) -> None:
        """Stop the hot reload manager.

        Issue #378: Uses lock to prevent race condition when stopping
        while a reload might be in progress.
        """
        try:
            async with self.reload_lock:
                if self.observer:
                    self.observer.stop()
                    self.observer.join(timeout=5)
                    self.observer = None
                self._loop = None

                self.watched_modules.clear()
                self.watched_paths.clear()

            logger.info("Hot reload manager stopped")

        except Exception as e:
            logger.error("Error stopping hot reload manager: %s", e)

    def register_module(self, module_name: str) -> None:
        """Register a module whose changes should schedule a backend restart"""
        try:
            self.watched_modules[module_name] = importlib.import_module(module_name)
            logger.debug("Registered module for hot reload: %s", module_name)
        except ImportError as e:
            logger.warning("Could not register module %s: %s", module_name, e)

    def register_chat_workflow_modules(self) -> None:
        """Register all chat workflow modules for hot reloading"""
        for module_name in self.chat_workflow_modules:
            self.register_module(module_name)

    async def reload_module(self, module_name: str) -> BackendRestart | None:
        """Pick up changed code for a registered module by scheduling a backend restart (#22946).

        Returns the restart (``scheduled`` False when it joined one already pending), or None when the module
        is not registered. Raises ``BackendRestartUnavailable`` when the updater cannot be asked. The module is
        never re-imported in this process.
        """
        if module_name not in self.watched_modules:
            logger.warning("Module %s not registered for hot reload", module_name)
            return None
        async with self.reload_lock:
            return await schedule_backend_restart(f"hot reload of {module_name}")

    async def reload_chat_workflow(self) -> Dict[str, BackendRestart]:
        """Schedule the restart for the registered chat workflow modules; modules not registered are absent."""
        results: Dict[str, BackendRestart] = {}
        for module_name in self.chat_workflow_modules:
            ticket = await self.reload_module(module_name)
            if ticket is not None:
                results[module_name] = ticket
        logger.info("Chat workflow restart requests: %d registered module(s)", len(results))
        return results

    def dispatch_file_change(self, file_path: Path) -> concurrent.futures.Future | None:
        """Hand a file event from the Observer thread to this manager's loop.

        Returns the retained future, or ``None`` when nothing was scheduled --
        the caller must not record the event as handled in that case (#15636).
        """
        return fire_and_forget_threadsafe(
            self._handle_file_change(file_path),
            name=f"hot-reload-{file_path.name}",
            loop=self._loop,
        )

    async def _handle_file_change(self, file_path: Path) -> None:
        """Handle a file change event"""
        try:
            # Convert file path to module name
            module_name = self._path_to_module_name(file_path)

            if module_name and module_name in self.watched_modules:
                logger.debug("File changed: %s -> reloading %s", file_path, module_name)
                await self.reload_module(module_name)

        except Exception as e:
            logger.error("Error handling file change for %s: %s", file_path, e)

    def _path_to_module_name(self, file_path: Path) -> str | None:
        """The importable module name of a file under the backend root (``async_chat_workflow.py`` ->
        ``async_chat_workflow``), or None for a file outside it."""
        try:
            parts = file_path.relative_to(_SRC_ROOT).with_suffix("").parts
        except ValueError:
            return None
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts) or None

    def get_module(self, module_name: str) -> Any | None:
        """Get a registered module"""
        return self.watched_modules.get(module_name)

    def is_watching(self, module_name: str) -> bool:
        """Check if a module is being watched"""
        return module_name in self.watched_modules

    async def get_status(self) -> Dict[str, Any]:
        """Get hot reload manager status"""
        return {
            "running": self.observer is not None and self.observer.is_alive(),
            "watched_modules": list(self.watched_modules.keys()),
            "watched_paths": [str(path) for path in self.watched_paths],
        }


#: The lock file descriptor once this worker owns the watcher (a list, so it needs no ``global``).
_WATCHER_LOCK: list = []

# Global hot reload manager instance
hot_reload_manager = HotReloadManager()


# Convenience functions
async def start_hot_reload() -> None:
    """Start the global hot reload manager"""
    await hot_reload_manager.start()


async def stop_hot_reload() -> None:
    """Stop the global hot reload manager"""
    await hot_reload_manager.stop()


async def restore_hot_reload() -> None:
    """Start the watcher at boot when both development settings allow it (#22946).

    A watched save restarts the backend, which ends the process that owned the observer and its registrations;
    without this the second save would do nothing until a developer called ``/start`` again. ``start()`` and
    ``register_module`` log their own failures; any other error is logged here, never raised into startup.

    With several workers only the one that wins the advisory lock (taken inside ``start()``, so ``/start`` is
    bound by it too) runs an observer, so one save is watched once; the lock dies with its process.
    """
    if not hot_reload_allowed():
        return
    try:
        await hot_reload_manager.start()
        hot_reload_manager.register_chat_workflow_modules()
    except HotReloadOwnedElsewhere as exc:
        logger.info("Hot reload watcher not restored here: %s", exc)
    except Exception as exc:
        logger.warning("Hot reload watcher not restored: %s", exc, exc_info=True)


def _lock_path() -> Path:
    """One lock per checkout or install (``autobot_shared.paths.shared_cache_path``), never machine-global."""
    return shared_cache_path("hot-reload-watcher.lock")


def _claim_watcher(path: Path | None = None, held: list | None = None) -> bool:
    """Take the cross-process advisory lock that makes this worker the one watcher.

    False when another process holds it, and also when the lock file cannot be opened (permissions, a symlink
    planted at the path, a read-only directory): a warning is logged and startup carries on without a watcher.
    POSIX-only by design: the backend already imports ``fcntl`` at module scope (``utils/chromadb_store_repairs.py``).
    """
    held = _WATCHER_LOCK if held is None else held
    if held:
        return True
    try:
        target = path or _lock_path()
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)  # never follows a planted symlink
    except OSError as exc:
        logger.warning("Hot reload watcher lock unavailable (%s); no watcher in this worker", exc)
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    held.append(fd)  # held for the life of the process
    return True


async def reload_chat_workflow() -> Dict[str, BackendRestart]:
    """Schedule the restart for the chat workflow modules"""
    return await hot_reload_manager.reload_chat_workflow()


async def get_hot_reload_status() -> Dict[str, Any]:
    """Get hot reload status"""
    return await hot_reload_manager.get_status()
