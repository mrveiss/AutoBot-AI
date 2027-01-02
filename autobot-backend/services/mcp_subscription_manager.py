# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
MCP Resource Subscription Manager - MVA-2166

Manages subscriptions to MCP resources and publishes change notifications
via the LiveEventManager WebSocket infrastructure.

Architecture:
- Subscription registry: tracks which sessions are subscribed to which resource URIs
- File watchers: monitors filesystem changes
- Git watchers: detects commits and branch updates
- Knowledge watchers: detects document changes in ChromaDB
- Event publishing: sends notifications via WebSocket channels

Channel names, the record every process reads and the access rule: ``mcp_resource_channels.py``.
A file is watched in the process that took the subscription and in the processes whose sockets follow
it; the holder of its lease publishes, and another takes over when it stops. A watch ends when the
record is gone, or when the file may no longer be read (#24551).
"""

import asyncio
from collections import defaultdict
from itertools import count
from pathlib import Path
from typing import Awaitable, Callable, Dict, Set

from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from constants.event_stream_constants import MCP_SUBSCRIPTIONS_PER_CALLER
from live_event_manager import get_live_event_manager, publish_live_event
from services.mcp_resource_channels import (
    forget_resource,
    forget_subscriber,
    may_watch_file,
    mcp_resource_channel,
    record_subscriber,
    still_followed,
    watch_lease,
)

logger = get_logger(__name__)

#: Stands in the registry for the sockets this process serves, whose subscription another took.
_SOCKET_FOLLOWERS = "socket-followers"


class MCPSubscriptionManager:
    """Manages subscriptions to MCP resources and publishes change events."""

    def __init__(self) -> None:
        self._subscriptions: Dict[str, Set[str]] = defaultdict(set)  # uri -> set of session_ids
        self._session_subscriptions: Dict[str, Dict[str, int]] = defaultdict(dict)  # session_id -> uri -> order made
        self._order = count()
        self._lock = asyncio.Lock()
        self._recorded: Set[str] = set()  # uris whose record other processes can read (#24551)
        self._file_watchers: Dict[str, asyncio.Task] = {}  # uri -> watcher task

    async def subscribe(self, session_id: str, uri: str, may_read: Callable[[], Awaitable[bool]] | None = None) -> bool:
        """Subscribe a session to a resource URI.

        Args:
            session_id: Unique session identifier
            uri: Resource URI to subscribe to
            may_read: The read rule of the resource for this caller, where the route has not applied it

        Returns:
            True if subscription was successful, False otherwise
        """
        if not uri:
            logger.warning("Cannot subscribe to empty URI")
            return False
        if may_read is not None and not await may_read():
            return False

        async with self._lock:
            self._subscriptions[uri].add(session_id)
            self._session_subscriptions[session_id][uri] = next(self._order)
            logger.info("Session %s subscribed to resource: %s", session_id[:8], uri)
            # Under the lock, so that the end of a former subscription cannot drop this one.
            if await record_subscriber(uri, session_id):
                self._recorded.add(uri)

        # Start file watcher if this is a file:// URI
        if uri.startswith("file://"):
            await self._ensure_file_watcher(uri)
        await self._end_beyond_limit(session_id)

        return True

    async def _end_beyond_limit(self, session_id: str) -> None:
        """End the caller's oldest subscriptions above the limit; *session_id* is ``caller:session``."""
        caller = session_id.split(":", 1)[0]
        held = sorted(
            (made, session, uri)
            for session, uris in self._session_subscriptions.items()
            if session.split(":", 1)[0] == caller
            for uri, made in uris.items()
        )
        for _, session, uri in held[: max(0, len(held) - MCP_SUBSCRIPTIONS_PER_CALLER)]:
            await self.unsubscribe(session, uri)

    async def unsubscribe(self, session_id: str, uri: str) -> bool:
        """Unsubscribe a session from a resource URI.

        Args:
            session_id: Session identifier
            uri: Resource URI to unsubscribe from

        Returns:
            True if unsubscription was successful
        """
        async with self._lock:
            if uri in self._subscriptions:
                self._subscriptions[uri].discard(session_id)
                if not self._subscriptions[uri]:
                    # No more subscribers for this URI
                    del self._subscriptions[uri]
                    # Stop file watcher if it exists
                    if uri in self._file_watchers:
                        self._file_watchers[uri].cancel()
                        del self._file_watchers[uri]
                        logger.debug("Stopped file watcher for: %s", uri)

            if session_id in self._session_subscriptions:
                self._session_subscriptions[session_id].pop(uri, None)
                if not self._session_subscriptions[session_id]:
                    del self._session_subscriptions[session_id]

        await forget_subscriber(uri, session_id)
        logger.info("Session %s unsubscribed from resource: %s", session_id[:8], uri)
        return True

    async def unsubscribe_session(self, session_id: str) -> int:
        """Unsubscribe a session from all resources.

        Args:
            session_id: Session identifier to remove

        Returns:
            Number of subscriptions removed
        """
        async with self._lock:
            uris = self._session_subscriptions.pop(session_id, {})
            for uri in uris:
                if uri in self._subscriptions:
                    self._subscriptions[uri].discard(session_id)
                    if not self._subscriptions[uri]:
                        del self._subscriptions[uri]
                        # Stop file watcher if no more subscribers
                        if uri in self._file_watchers:
                            self._file_watchers[uri].cancel()
                            del self._file_watchers[uri]

        for uri in uris:
            await forget_subscriber(uri, session_id)
        logger.info("Session %s unsubscribed from %d resources", session_id[:8], len(uris))
        return len(uris)

    async def publish_change(self, uri: str, change_type: str, payload: dict) -> int:
        """Publish a resource change event to all subscribers.

        Args:
            uri: Resource URI that changed
            change_type: Type of change (modified, created, deleted, etc.)
            payload: Additional change information

        Returns:
            Number of notifications sent
        """
        async with self._lock:
            session_ids = self._subscriptions.get(uri, set()).copy()

        if not session_ids:
            logger.debug("No subscribers for resource change: %s", uri)
            return 0

        channel = mcp_resource_channel(uri)
        event_payload = {"uri": uri, "change_type": change_type, **payload}

        sent = await publish_live_event(channel, "mcp_resource_changed", event_payload)
        logger.info(
            "Published resource change for %s (type=%s, subscribers=%d, sent=%d)",
            uri,
            change_type,
            len(session_ids),
            sent,
        )
        return sent

    def subscribed_uri(self, channel: str) -> str | None:
        """The resource this process holds a subscription for under *channel*."""
        return next((uri for uri in self._subscriptions if mcp_resource_channel(uri) == channel), None)

    async def follow_recorded(self, uri: str) -> None:
        """Watch *uri* for sockets of this process, so its watch outlives the process that took it."""
        async with self._lock:
            self._subscriptions[uri].add(_SOCKET_FOLLOWERS)
            self._session_subscriptions[_SOCKET_FOLLOWERS][uri] = next(self._order)
            self._recorded.add(uri)
        if uri.startswith("file://"):
            await self._ensure_file_watcher(uri)

    def _drop(self, uri: str) -> None:
        """Forget *uri* here (caller holds the lock); its watcher, the caller, then ends."""
        for session_id in self._subscriptions.pop(uri, set()):
            self._session_subscriptions[session_id].pop(uri, None)
            if not self._session_subscriptions[session_id]:
                del self._session_subscriptions[session_id]
        self._file_watchers.pop(uri, None)
        self._recorded.discard(uri)

    async def _ended_elsewhere(self, uri: str) -> bool:
        """Whether the last follower has gone through another process; if so, forget it here too."""
        if uri not in self._recorded or await still_followed(uri):
            return False
        async with self._lock:
            if await still_followed(uri):  # a subscription landed meanwhile
                return False
            self._drop(uri)
        return True

    async def _ensure_file_watcher(self, uri: str) -> None:
        """Ensure a file watcher exists for a file:// URI; a file not there yet is reported once made."""
        if uri in self._file_watchers or not uri.startswith("file://"):
            return
        path = Path(uri.removeprefix("file://"))
        self._file_watchers[uri] = asyncio.create_task(self._watch_file(uri, path))
        get_live_event_manager().at_shutdown("mcp-watchers", self.shutdown)
        logger.info("Started file watcher for: %s", uri)

    async def _watch_file(self, uri: str, path: Path) -> None:
        """Look at a followed file until nobody follows it."""
        lease = watch_lease(uri)
        try:
            last_mtime = path.stat().st_mtime if path.exists() else None
            keep_going = True
            while keep_going:
                await asyncio.sleep(1.0)  # Poll interval
                keep_going, last_mtime = await self._look(uri, path, lease, last_mtime)
        except asyncio.CancelledError:
            logger.debug("File watcher cancelled: %s", uri)
        except Exception as e:
            logger.error("File watcher error for %s: %s", uri, e)
        finally:
            if self._file_watchers.get(uri) is asyncio.current_task():
                del self._file_watchers[uri]  # whatever ended it, the next follower starts a new one
            await lease.release()

    async def shutdown(self) -> None:
        """Cancel every file watcher and wait for each to release its lease."""
        watchers = list(self._file_watchers.values())
        for watcher in watchers:
            watcher.cancel()
        await asyncio.gather(*watchers, return_exceptions=True)
        self._file_watchers.clear()

    async def _look(self, uri: str, path: Path, lease: LeaderLease, last_mtime: float | None) -> tuple:
        """One look: ``(whether to go on, the modification time now known)``."""
        async with self._lock:
            followed = uri in self._subscriptions
        if not followed or await self._ended_elsewhere(uri):
            return False, last_mtime
        if not may_watch_file(str(path)):  # what the path leads to can change after the subscription
            async with self._lock:
                self._drop(uri)
            await forget_resource(uri)
            return False, last_mtime
        if await lease.hold_or_refresh() is False:
            return True, last_mtime  # another process watches it
        return True, await self._notice_change(uri, path, last_mtime)

    async def _notice_change(self, uri: str, path: Path, last_mtime: float | None) -> float | None:
        """Publish what happened to the file since *last_mtime*; returns the time now seen."""
        try:
            if not path.exists():
                if last_mtime is not None:
                    await self.publish_change(uri, "deleted", {})
                return None
            current = path.stat()
            if current.st_mtime != last_mtime:
                change = "created" if last_mtime is None else "modified"
                await self.publish_change(uri, change, {"size": current.st_size})
            return current.st_mtime
        except Exception as e:
            logger.error("Error checking file %s: %s", path, e)
            return last_mtime

    def get_subscription_stats(self) -> dict:
        """Get subscription statistics.

        Returns:
            Dictionary with subscription counts
        """
        return {
            "total_subscriptions": sum(len(sessions) for sessions in self._subscriptions.values()),
            "unique_resources": len(self._subscriptions),
            "active_sessions": len(self._session_subscriptions),
            "active_file_watchers": len(self._file_watchers),
        }


get_mcp_subscription_manager = lazy_singleton(MCPSubscriptionManager)
