# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Documentation Watcher Service - Real-time sync for documentation changes.

Issue #165: Watches the docs/ directory for changes and triggers incremental
reindexing of modified documentation files.

Features:
- File system monitoring using watchdog
- Debounced change detection (avoids rapid reindexing)
- Incremental reindexing (only changed files)
- WebSocket notifications for frontend updates
- Background processing to avoid blocking
"""

import asyncio
import concurrent.futures
import inspect
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Set

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from autobot_shared.async_compat import fire_and_forget_threadsafe
from autobot_shared.kb_doc_set import in_doc_set
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root
from autobot_shared.singleton_factory import lazy_singleton

logger = get_logger(__name__)

# Project paths
PROJECT_ROOT = project_root()  # #18101: the canonical resolver, not a depth
DOCS_DIR = PROJECT_ROOT / "docs"

# Debounce settings
DEBOUNCE_SECONDS = 2.0  # Wait for file to stabilize before reindexing
BATCH_WINDOW_SECONDS = 5.0  # Batch multiple changes within this window


class DocumentationChangeHandler(FileSystemEventHandler):
    """Handles file system events for documentation files."""

    def __init__(self, watcher: "DocumentationWatcherService") -> None:
        """Initialize handler with reference to watcher service."""
        self.watcher = watcher
        self._last_event_time: Dict[str, float] = {}

    def on_modified(self, event: FileSystemEvent) -> None:
        """Handle file modification events."""
        if event.is_directory:
            return
        self._handle_change(event.src_path, "modified")

    def on_created(self, event: FileSystemEvent) -> None:
        """Handle file creation events."""
        if event.is_directory:
            return
        self._handle_change(event.src_path, "created")

    def on_deleted(self, event: FileSystemEvent) -> None:
        """Handle file deletion events."""
        if event.is_directory:
            return
        self._handle_change(event.src_path, "deleted")

    def _handle_change(self, file_path: str, change_type: str) -> None:
        """Process a file change event with debouncing."""
        path = Path(file_path)

        # Only process markdown files
        if path.suffix.lower() not in (".md", ".markdown"):
            return

        # Skip archive directories
        if "archive" in str(path).lower():
            return

        # The batch index reads the canonical set; this path holds to it too (#20063)
        if not path.is_relative_to(PROJECT_ROOT) or not in_doc_set(path.relative_to(PROJECT_ROOT).as_posix()):
            return

        # Debounce rapid changes
        now = time.time()
        last_seen = self._last_event_time.get(file_path)
        if last_seen is not None and now - last_seen < DEBOUNCE_SECONDS:
            return

        # #15636: this method runs on the watchdog Observer thread, which has no
        # running event loop. ``asyncio.create_task`` raised RuntimeError here on
        # every event, so nothing was ever queued -- and because the debounce
        # stamp used to be written BEFORE the failing call, the handler looked
        # alive while doing nothing. The stamp is now written only once the
        # cross-thread hand-off has actually scheduled the coroutine, so a failed
        # dispatch is not suppressed as a duplicate next time round.
        if self.watcher.dispatch_change(path, change_type) is None:
            return

        self._last_event_time[file_path] = now


class DocumentationWatcherService:
    """
    Service for monitoring documentation changes and triggering reindexing.

    Issue #165: Provides real-time sync between docs/ changes and the knowledge base.
    """

    def __init__(self) -> None:
        """Initialize the documentation watcher service."""
        self._observer: Observer | None = None
        self._handler: DocumentationChangeHandler | None = None
        # The loop that ``start()`` ran on. The Observer thread needs it to hand
        # work back across the thread boundary (#15636).
        self._loop: asyncio.AbstractEventLoop | None = None
        self._is_running = False
        self._pending_changes: Dict[Path, str] = {}  # path -> change_type
        self._change_lock = asyncio.Lock()
        self._processing_task: asyncio.Task | None = None
        self._last_batch_time = 0.0
        self._event_callbacks: Set[Callable] = set()
        self._stats = {
            "files_indexed": 0,
            "last_change": None,
            "errors": 0,
        }

    async def start(self) -> bool:
        """
        Start watching the documentation directory.

        Returns:
            True if started successfully, False otherwise.
        """
        if self._is_running:
            logger.info("Documentation watcher already running")
            return True

        try:
            # Ensure docs directory exists
            if not DOCS_DIR.exists():
                logger.warning("Documentation directory does not exist: %s", DOCS_DIR)
                return False

            # Capture the loop before the Observer thread starts: its callbacks
            # cannot reach a loop they are not running on any other way (#15636).
            self._loop = asyncio.get_running_loop()

            # Create observer and handler
            self._handler = DocumentationChangeHandler(self)
            self._observer = Observer()
            self._observer.schedule(self._handler, str(DOCS_DIR), recursive=True)

            # Start observer in background thread
            self._observer.start()
            self._is_running = True

            logger.info("Documentation watcher started - monitoring: %s", DOCS_DIR)
            return True

        except Exception as e:
            logger.error("Failed to start documentation watcher: %s", e)
            self._stats["errors"] += 1
            return False

    async def stop(self) -> None:
        """Stop watching the documentation directory."""
        if not self._is_running:
            return

        try:
            if self._observer:
                self._observer.stop()
                self._observer.join(timeout=5.0)
                self._observer = None

            if self._processing_task and not self._processing_task.done():
                self._processing_task.cancel()
                try:
                    await self._processing_task
                except asyncio.CancelledError:
                    pass

            self._handler = None
            self._loop = None
            self._is_running = False
            self._pending_changes.clear()

            logger.info("Documentation watcher stopped")

        except Exception as e:
            logger.error("Error stopping documentation watcher: %s", e)

    def dispatch_change(self, file_path: Path, change_type: str) -> concurrent.futures.Future | None:
        """Hand a file event from the Observer thread to this service's loop.

        Called from the watchdog Observer thread, which is not running the event
        loop, so :func:`asyncio.create_task` cannot start the coroutine there.

        Args:
            file_path: Path to the changed file.
            change_type: Type of change (created, modified, deleted).

        Returns:
            The retained future, or ``None`` when nothing was scheduled -- the
            caller must not record the event as handled in that case.
        """
        return fire_and_forget_threadsafe(
            self.queue_change(file_path, change_type),
            name=f"docs-watcher-{change_type}",
            loop=self._loop,
        )

    async def queue_change(self, file_path: Path, change_type: str) -> None:
        """
        Queue a file change for processing.

        Args:
            file_path: Path to the changed file
            change_type: Type of change (created, modified, deleted)
        """
        async with self._change_lock:
            self._pending_changes[file_path] = change_type
            self._last_batch_time = time.time()

        # Start batch processing if not already running
        if self._processing_task is None or self._processing_task.done():
            self._processing_task = asyncio.create_task(self._process_pending_changes())

    async def _process_pending_changes(self) -> None:
        """Process pending file changes after batch window."""
        # Wait for batch window to complete
        await asyncio.sleep(BATCH_WINDOW_SECONDS)

        async with self._change_lock:
            if not self._pending_changes:
                return

            changes = dict(self._pending_changes)
            self._pending_changes.clear()

        # Process each change
        for file_path, change_type in changes.items():
            await self._process_single_change(file_path, change_type)

    async def _process_single_change(self, file_path: Path, change_type: str) -> None:
        """
        Process a single file change.

        Args:
            file_path: Path to the changed file
            change_type: Type of change
        """
        try:
            logger.info("Processing documentation change: %s (%s)", file_path.name, change_type)

            if change_type == "deleted":
                await self._handle_deletion(file_path)
            else:
                await self._handle_update(file_path)

            self._stats["last_change"] = datetime.now(tz=timezone.utc).isoformat()
            self._stats["files_indexed"] += 1

            # Notify callbacks
            await self._notify_change(file_path, change_type)

        except Exception as e:
            logger.error("Error processing documentation change %s: %s", file_path, e)
            self._stats["errors"] += 1

    async def _handle_update(self, file_path: Path) -> None:
        """
        Handle a file creation or modification via DocIndexerService.

        Issue #1385: Uses ChromaDB-based DocIndexerService instead of Redis KB.
        Issue #2547: After successful indexing, propagate staleness through the
        mesh graph and enqueue affected nodes for re-embedding.
        Issue #4453: Enqueue the re-index onto DocumentSyncQueue so a worker
        crash mid-batch no longer leaves the document silently stale — the
        persistent queue retries up to MAX_ATTEMPTS with priority ordering.

        Args:
            file_path: Path to the updated file
        """
        try:
            from services.knowledge.doc_indexer import get_doc_indexer_service
            from services.knowledge.sync_queue import SyncReason

            indexer = get_doc_indexer_service()
            if not await indexer.initialize():
                logger.error("DocIndexerService not available for reindexing")
                return

            await indexer.enqueue_reindex(str(file_path), reason=SyncReason.CONTENT_CHANGED)
            logger.info("Enqueued re-index for documentation: %s", file_path.name)
            doc_id = str(file_path.relative_to(PROJECT_ROOT))
            await self._propagate_staleness_for_doc(doc_id)

        except Exception as e:
            logger.error("Error updating documentation %s: %s", file_path, e)
            raise

    async def _propagate_staleness_for_doc(self, doc_id: str) -> None:
        """Propagate staleness scores from a re-indexed document through the mesh graph.

        Issue #2547: Reads mesh edges from Redis, runs BFS propagation, stores scores,
        and enqueues strongly-affected nodes for re-embedding.

        Args:
            doc_id: Relative path used as the node identifier in the mesh graph.
        """
        try:
            from autobot_shared.redis_client import get_async_redis_client
            from services.mesh_brain.staleness_propagator import (
                RedisGraphAdapter,
                enqueue_for_reembedding,
                propagate_staleness,
                store_staleness_scores,
            )

            redis = await get_async_redis_client(database="main")
            graph = RedisGraphAdapter(redis)
            staleness_result = await propagate_staleness(graph, doc_id)
            stored = await store_staleness_scores(redis, staleness_result.scores)
            flagged = staleness_result.flagged_for_reembedding()
            enqueued = await enqueue_for_reembedding(redis, flagged)
            logger.info(
                "Staleness propagation for %s: %d scores stored, %d nodes enqueued for re-embedding",
                doc_id,
                stored,
                enqueued,
            )
        except Exception as exc:
            # Staleness propagation is best-effort; a failure must not break indexing.
            logger.warning("Staleness propagation failed for %s: %s", doc_id, exc)

    async def _handle_deletion(self, file_path: Path) -> None:
        """
        Handle a file deletion by removing its chunks from ChromaDB.

        Issue #1385: Deletes chunks from autobot_docs collection by file_path
        metadata filter instead of scanning Redis facts.

        Args:
            file_path: Path to the deleted file
        """
        try:
            from services.knowledge.doc_indexer import get_doc_indexer_service

            indexer = get_doc_indexer_service()
            if not await indexer.initialize():
                logger.error("DocIndexerService not available for deletion")
                return

            relative_path = str(file_path.relative_to(PROJECT_ROOT))

            # Delete all chunks with this file_path from ChromaDB
            if indexer._collection:
                try:
                    await asyncio.to_thread(indexer._collection.delete, where={"file_path": relative_path})
                    logger.info("Removed chunks for deleted file: %s", file_path.name)
                except Exception as del_err:
                    logger.warning(
                        "Could not delete chunks for %s: %s",
                        file_path.name,
                        del_err,
                    )

        except Exception as e:
            logger.error("Error handling deletion %s: %s", file_path, e)
            raise

    async def _notify_change(self, file_path: Path, change_type: str) -> None:
        """
        Notify registered callbacks about a documentation change.

        Args:
            file_path: Path to the changed file
            change_type: Type of change
        """
        event_data = {
            "type": "documentation_change",
            "file_path": str(file_path.relative_to(PROJECT_ROOT)),
            "change_type": change_type,
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        }

        for callback in self._event_callbacks:
            try:
                if inspect.iscoroutinefunction(callback):
                    await callback(event_data)
                else:
                    callback(event_data)
            except Exception as e:
                logger.warning("Error in documentation change callback: %s", e)

    def register_callback(self, callback: Callable) -> None:
        """
        Register a callback for documentation changes.

        Args:
            callback: Function to call on changes
        """
        self._event_callbacks.add(callback)

    def unregister_callback(self, callback: Callable) -> None:
        """
        Unregister a callback.

        Args:
            callback: Function to remove
        """
        self._event_callbacks.discard(callback)

    def get_stats(self) -> Dict[str, Any]:
        """
        Get watcher statistics.

        Returns:
            Dictionary with statistics
        """
        return {
            **self._stats,
            "is_running": self._is_running,
            "pending_changes": len(self._pending_changes),
            "docs_directory": str(DOCS_DIR),
        }

    @property
    def is_running(self) -> bool:
        """Check if watcher is running."""
        return self._is_running


# Convenience functions
get_documentation_watcher = lazy_singleton(DocumentationWatcherService)
"""Get the documentation watcher singleton instance."""


async def start_documentation_watcher() -> bool:
    """Start the documentation watcher service."""
    watcher = get_documentation_watcher()
    return await watcher.start()


async def stop_documentation_watcher() -> None:
    """Stop the documentation watcher service."""
    watcher = get_documentation_watcher()
    await watcher.stop()
