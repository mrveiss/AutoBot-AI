# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
KB Folder Watcher Service - Auto-ingest files from watched directories.

Issue #9000: Watches user-configured directories for new files and automatically
ingests them into knowledge base collections.

Features:
- Multiple watch folders with individual configurations
- Support for PDF, DOCX, TXT, MD, CSV, HTML files
- Per-folder target KB collection
- Redis-based configuration persistence
- Debounced change detection
- Background processing
"""

import asyncio
import concurrent.futures
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from watchdog.observers import Observer

from autobot_shared.async_compat import fire_and_forget_threadsafe
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.time_utils import utc_timestamp
from services.kb_folder_events import KBFolderChangeHandler, take_quiet
from services.kb_watch_ingest import ingest_stored, ingest_watched_file, read_watched_text, remove_watched_file

logger = get_logger(__name__)

# Redis keys
WATCH_FOLDERS_KEY = "kb:watch_folders"
WATCH_FOLDER_CONFIG_PREFIX = "kb:watch_folder:"

# A file is read or removed once nothing has happened to it for this long.
BATCH_WINDOW_SECONDS = 5.0

# How long a stop waits for an Observer thread to end.
_OBSERVER_JOIN_SECONDS = 5.0

# What a write that did not finish leaves behind. A long text is written over the old one chunk by chunk.
_EARLIER_VERSION = {
    "partial": "the stored document now mixes earlier and new text",
    "timeout": "the earlier version may be partly overwritten",
    "error": "the earlier version may be partly overwritten",
}


class WatchFolderConfig:
    """Configuration for a single watch folder."""

    def __init__(
        self,
        folder_id: str,
        path: str,
        collection: str,
        enabled: bool = True,
        file_types: Optional[List[str]] = None,
        recursive: bool = True,
        category: str = "uploads",
        tags: Optional[List[str]] = None,
    ):
        self.folder_id = folder_id
        self.path = path
        self.collection = collection
        self.enabled = enabled
        self.file_types = file_types or ["pdf", "docx", "txt", "md", "csv", "html"]
        self.recursive = recursive
        self.category = category
        self.tags = tags or []
        self.created_at = utc_timestamp()
        self.watching_stopped = False  # of this process only: what an ended Observer still hands over is dropped

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "folder_id": self.folder_id,
            "path": self.path,
            "collection": self.collection,
            "enabled": self.enabled,
            "file_types": self.file_types,
            "recursive": self.recursive,
            "category": self.category,
            "tags": self.tags,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WatchFolderConfig":
        """Create from dictionary."""
        return cls(
            folder_id=data["folder_id"],
            path=data["path"],
            collection=data["collection"],
            enabled=data.get("enabled", True),
            file_types=data.get("file_types"),
            recursive=data.get("recursive", True),
            category=data.get("category", "uploads"),
            tags=data.get("tags", []),
        )


class KBFolderWatcherService:
    """
    Service for monitoring user-configured folders and auto-ingesting files into KB.

    Issue #9000: Provides automatic document ingestion from watched directories.
    """

    def __init__(self) -> None:
        """Initialize the KB folder watcher service."""
        self._observers: Dict[str, Observer] = {}  # folder_id -> Observer
        self._handlers: Dict[str, KBFolderChangeHandler] = {}  # folder_id -> Handler
        self._configs: Dict[str, WatchFolderConfig] = {}  # folder_id -> Config
        self._is_running = False
        self._pending_changes: Dict[str, Dict[Path, tuple]] = {}  # folder_id -> {path: (change_type, seen)}
        self._change_lock = asyncio.Lock()
        self._processing_tasks: Dict[str, asyncio.Task] = {}
        # The loop the watchers were started on; the Observer threads need it to
        # hand work back across the thread boundary (#15636).
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stats: Dict[str, Dict[str, Any]] = {}  # folder_id -> stats

    async def initialize(self) -> bool:
        """
        Initialize the service by loading configurations from Redis.

        Returns:
            True if initialized successfully.
        """
        try:
            redis = await get_async_redis_client(database="main")

            # Load all watch folder IDs
            folder_ids = await redis.smembers(WATCH_FOLDERS_KEY)

            if not folder_ids:
                logger.info("No watch folders configured")
                return True

            # Load each watch folder config
            for folder_id in folder_ids:
                config_key = f"{WATCH_FOLDER_CONFIG_PREFIX}{folder_id}"
                config_data = await redis.get(config_key)

                if config_data:
                    try:
                        config_dict = json.loads(config_data)
                        config = WatchFolderConfig.from_dict(config_dict)
                        self._configs[folder_id] = config

                        # Initialize stats
                        self._stats[folder_id] = {
                            "files_ingested": 0,
                            "last_change": None,
                            "errors": 0,
                            "last_error": None,
                        }

                        logger.info("Loaded watch folder config: %s (%s)", folder_id, config.path)
                    except Exception as e:
                        logger.error("Failed to load watch folder %s: %s", folder_id, e)

            self._is_running = True
            logger.info("KB Folder Watcher initialized with %d folders", len(self._configs))
            return True

        except Exception as e:
            logger.error("Failed to initialize KB Folder Watcher: %s", e)
            return False

    async def add_watch_folder(self, config: WatchFolderConfig) -> bool:
        """
        Add a new watch folder.

        Args:
            config: Watch folder configuration

        Returns:
            True if added successfully.
        """
        try:
            # Validate path exists
            path = Path(config.path)
            if not path.exists():
                logger.warning("Watch folder path does not exist: %s", config.path)
                return False

            if not path.is_dir():
                logger.warning("Watch folder path is not a directory: %s", config.path)
                return False

            # Save to Redis
            redis = await get_async_redis_client(database="main")
            config_key = f"{WATCH_FOLDER_CONFIG_PREFIX}{config.folder_id}"
            await redis.set(config_key, json.dumps(config.to_dict()))
            await redis.sadd(WATCH_FOLDERS_KEY, config.folder_id)

            # Add to local configs
            self._configs[config.folder_id] = config
            self._stats[config.folder_id] = {
                "files_ingested": 0,
                "last_change": None,
                "errors": 0,
                "last_error": None,
            }

            # Start watching if enabled
            if config.enabled:
                await self._start_watching_folder(config)

            logger.info("Added watch folder: %s (%s)", config.folder_id, config.path)
            return True

        except Exception as e:
            logger.error("Failed to add watch folder %s: %s", config.folder_id, e)
            return False

    async def remove_watch_folder(self, folder_id: str) -> bool:
        """
        Remove a watch folder.

        Args:
            folder_id: ID of the folder to remove

        Returns:
            True if removed successfully.
        """
        try:
            # Stop watching
            await self._stop_watching_folder(folder_id)

            # Remove from Redis
            redis = await get_async_redis_client(database="main")
            config_key = f"{WATCH_FOLDER_CONFIG_PREFIX}{folder_id}"
            await redis.delete(config_key)
            await redis.srem(WATCH_FOLDERS_KEY, folder_id)

            # Remove from local state
            self._configs.pop(folder_id, None)
            self._stats.pop(folder_id, None)

            logger.info("Removed watch folder: %s", folder_id)
            return True

        except Exception as e:
            logger.error("Failed to remove watch folder %s: %s", folder_id, e)
            return False

    async def update_watch_folder(self, folder_id: str, enabled: bool) -> bool:
        """
        Enable or disable a watch folder.

        Args:
            folder_id: ID of the folder
            enabled: Whether to enable or disable

        Returns:
            True if updated successfully.
        """
        try:
            if folder_id not in self._configs:
                logger.warning("Watch folder not found: %s", folder_id)
                return False

            config = self._configs[folder_id]
            config.enabled = enabled

            # Update Redis
            redis = await get_async_redis_client(database="main")
            config_key = f"{WATCH_FOLDER_CONFIG_PREFIX}{folder_id}"
            await redis.set(config_key, json.dumps(config.to_dict()))

            # Start or stop watching
            if enabled:
                await self._start_watching_folder(config)
            else:
                await self._stop_watching_folder(folder_id)

            logger.info("Updated watch folder %s: enabled=%s", folder_id, enabled)
            return True

        except Exception as e:
            logger.error("Failed to update watch folder %s: %s", folder_id, e)
            return False

    async def _start_watching_folder(self, config: WatchFolderConfig) -> bool:
        """Start watching a specific folder."""
        try:
            config.watching_stopped = False
            if config.folder_id in self._observers:
                logger.info("Already watching folder: %s", config.folder_id)
                return True

            path = Path(config.path)
            if not path.exists():
                logger.warning("Watch folder path does not exist: %s", config.path)
                return False

            # Capture the loop before the Observer thread starts: its callbacks
            # have no other way to reach a loop they do not run on (#15636).
            self._loop = asyncio.get_running_loop()

            # Create observer and handler
            handler = KBFolderChangeHandler(self, config)
            observer = Observer()
            observer.schedule(handler, str(path), recursive=config.recursive)

            # Start observer
            observer.start()

            self._observers[config.folder_id] = observer
            self._handlers[config.folder_id] = handler

            logger.info("Started watching folder: %s (%s)", config.folder_id, config.path)
            return True

        except Exception as e:
            logger.error("Failed to start watching folder %s: %s", config.folder_id, e)
            if config.folder_id in self._stats:
                self._stats[config.folder_id]["errors"] += 1
            return False

    async def _stop_watching_folder(self, folder_id: str) -> None:
        """Stop watching a specific folder, and drop what it still had to process.

        Everything is taken out before the first await, so a start or a second stop meanwhile finds a clean slate.
        """
        try:
            config = self._configs.get(folder_id)
            if config is not None:
                config.watching_stopped = True
            observer = self._observers.pop(folder_id, None)
            self._handlers.pop(folder_id, None)
            self._pending_changes.pop(folder_id, None)
            task = self._processing_tasks.pop(folder_id, None)
            if task is not None and not task.done():
                task.cancel()

            if observer is not None:
                observer.stop()
                await asyncio.to_thread(observer.join, _OBSERVER_JOIN_SECONDS)
                logger.info("Stopped watching folder: %s", folder_id)

            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        except Exception as e:
            logger.error("Error stopping watch folder %s: %s", folder_id, e)

    def _watched_config(self, folder_id: str) -> WatchFolderConfig | None:
        """The folder's configuration while it may be acted on: known, enabled and not stopped (#24415)."""
        config = self._configs.get(folder_id)
        if config is None or not config.enabled or config.watching_stopped:
            return None
        return config

    def dispatch_change(self, folder_id: str, file_path: Path, change_type: str) -> concurrent.futures.Future | None:
        """Hand a file event from an Observer thread to this service's loop.

        Returns the retained future, or ``None`` when nothing was scheduled --
        the caller must not record the event as handled in that case (#15636).
        """
        return fire_and_forget_threadsafe(
            self.queue_change(folder_id, file_path, change_type),
            name=f"kb-folder-watcher-{change_type}",
            loop=self._loop,
        )

    async def queue_change(self, folder_id: str, file_path: Path, change_type: str) -> None:
        """
        Queue a file change for processing.

        Args:
            folder_id: ID of the watch folder
            file_path: Path to the changed file
            change_type: Type of change (created, modified)
        """
        async with self._change_lock:
            if self._watched_config(folder_id) is None:
                return
            seen = asyncio.get_running_loop().time()
            self._pending_changes.setdefault(folder_id, {})[file_path] = (change_type, seen)
            # Under the lock the task ends under, so a change is never left without one.
            if folder_id not in self._processing_tasks or self._processing_tasks[folder_id].done():
                self._processing_tasks[folder_id] = asyncio.create_task(self._process_pending_changes(folder_id))

    async def _process_pending_changes(self, folder_id: str) -> None:
        """Process a folder's changes as their files fall quiet, until none is left (#24407)."""
        while True:
            async with self._change_lock:
                pending = self._pending_changes.get(folder_id)
                if not pending:
                    self._processing_tasks.pop(folder_id, None)
                    return
                due, wait = take_quiet(pending, asyncio.get_running_loop().time(), BATCH_WINDOW_SECONDS)
            if not due:
                await asyncio.sleep(wait)
            for file_path, change_type in due:
                # Written to again while an earlier file was processed: it is no longer quiet and has its own turn.
                if file_path in self._pending_changes.get(folder_id, {}):
                    continue
                await self._process_single_change(folder_id, file_path, change_type)

    def _record_error(self, folder_id: str, detail: str) -> None:
        """Count the failure and keep what it was.

        A bare ``errors`` count cannot tell a rejected write from a raised one, and
        it said the same thing for months while nothing was ingested at all. The
        count is not the report (#17531).
        """
        if folder_id not in self._stats:
            return
        self._stats[folder_id]["errors"] += 1
        self._stats[folder_id]["last_error"] = detail

    async def _process_single_change(self, folder_id: str, file_path: Path, change_type: str) -> None:
        """Process a single file change by ingesting into KB."""
        try:
            config = self._watched_config(folder_id)
            if config is None:
                return
            logger.info(
                "Processing KB file change: %s (%s) for folder %s",
                file_path.name,
                change_type,
                folder_id,
            )

            # A save by rename or `rm` then `cp` reports a delete for a file that is there: what is on disk
            # decides, not the last event (#17546, #24407).
            if await asyncio.to_thread(file_path.exists):
                await self._store_file(folder_id, config, file_path)
            elif change_type == "deleted":
                await self._remove_ingested_file(folder_id, file_path)
            else:
                logger.warning("File no longer exists: %s", file_path)

        except Exception as e:
            # exc_info: without the traceback, two AttributeErrors naming the same
            # attribute are one indistinguishable log line (#17531).
            logger.error("Error processing file change %s: %s", file_path, e, exc_info=True)
            reason = f"{type(e).__name__}: {getattr(e, 'detail', None) or e}"
            self._record_error(folder_id, f"{file_path.name} not stored, any earlier version is kept: {reason}")

    async def _store_file(self, folder_id: str, config: WatchFolderConfig, file_path: Path) -> None:
        """Store what the file holds now; one that holds no text any more takes its document with it."""
        content, pages = await read_watched_text(config.path, file_path)
        if not config.enabled or config.watching_stopped:  # disabled while the file was read
            return
        if not content:
            logger.info("No text in %s: removing what was stored from it", file_path.name)
            await self._remove_ingested_file(folder_id, file_path)
            return

        result = await ingest_watched_file(folder_id, config, file_path, content, pages)
        if not ingest_stored(result):
            status = result.get("status")
            detail = (
                f"{file_path.name} not stored, {_EARLIER_VERSION.get(status, 'any earlier version is kept')}: "
                f"knowledge base rejected the write: {status}: {result.get('message')}"
            )
            logger.error("KB ingest rejected -- %s", detail)
            self._record_error(folder_id, detail)
            return

        # Update stats
        if folder_id in self._stats:
            self._stats[folder_id]["files_ingested"] += 1
            self._stats[folder_id]["last_change"] = utc_timestamp()

        logger.info("Successfully ingested file: %s into collection %s", file_path.name, config.collection)

    async def _remove_ingested_file(self, folder_id: str, file_path: Path) -> None:
        """Remove what a watched file left in the Knowledge Base, once it is gone or empty (#17546).

        Nothing stored (`not_found`) and only a person's documents left (`kept`) are not failures.
        """
        result = await remove_watched_file(folder_id, file_path)
        status = result.get("status")

        if status in ("removed", "partly_removed"):
            if folder_id in self._stats:
                self._stats[folder_id]["files_removed"] = (
                    self._stats[folder_id].get("files_removed", 0) + result["removed"]
                )
                self._stats[folder_id]["last_change"] = utc_timestamp()
            logger.info("Removed %d KB document(s) for file %s", result["removed"], file_path.name)
            if status == "partly_removed":  # for a person to see: nothing comes back to the rest by itself
                counts = f"{result['removed']} removed, {result['kept']} kept"
                self._record_error(folder_id, f"{file_path.name} was removed only in part: {counts}")
            return
        if status in ("not_found", "kept"):
            logger.info("Nothing of the watch folder's own to remove for %s (%s)", file_path.name, status)
            return

        detail = f"removing {file_path.name}: {result.get('message', status)}"
        logger.warning("KB removal did not complete for %s -- %s", file_path.name, detail)
        self._record_error(folder_id, detail)

    async def start_all(self) -> bool:
        """Start watching all enabled folders."""
        if not self._is_running:
            await self.initialize()

        success_count = 0
        for config in self._configs.values():
            if config.enabled:
                if await self._start_watching_folder(config):
                    success_count += 1

        logger.info("Started watching %d/%d folders", success_count, len(self._configs))
        return success_count > 0

    async def stop_all(self) -> None:
        """Stop watching all folders."""
        folder_ids = list(self._observers.keys())
        for folder_id in folder_ids:
            await self._stop_watching_folder(folder_id)

        self._is_running = False
        logger.info("Stopped all watch folders")

    def get_watch_folders(self) -> List[Dict[str, Any]]:
        """Get all watch folder configurations with stats."""
        result = []
        for folder_id, config in self._configs.items():
            stats = self._stats.get(folder_id, {})
            result.append(
                {
                    **config.to_dict(),
                    "is_watching": folder_id in self._observers,
                    "stats": stats,
                }
            )
        return result

    def get_stats(self) -> Dict[str, Any]:
        """Get overall watcher statistics."""
        total_folders = len(self._configs)
        active_folders = len(self._observers)
        total_ingested = sum(s.get("files_ingested", 0) for s in self._stats.values())
        total_errors = sum(s.get("errors", 0) for s in self._stats.values())

        return {
            "is_running": self._is_running,
            "total_folders": total_folders,
            "active_folders": active_folders,
            "total_files_ingested": total_ingested,
            "total_errors": total_errors,
            # An error count with no cause is what let this service report
            # thousands of failures and nothing actionable (#17531).
            "last_errors": {
                folder_id: stats["last_error"] for folder_id, stats in self._stats.items() if stats.get("last_error")
            },
            "folders": self.get_watch_folders(),
        }


# Singleton instance
get_kb_folder_watcher = lazy_singleton(KBFolderWatcherService)
"""Get the KB folder watcher singleton instance."""


async def start_kb_folder_watcher() -> bool:
    """Start the KB folder watcher service."""
    watcher = get_kb_folder_watcher()
    return await watcher.start_all()


async def stop_kb_folder_watcher() -> None:
    """Stop the KB folder watcher service."""
    watcher = get_kb_folder_watcher()
    await watcher.stop_all()
