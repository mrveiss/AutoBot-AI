# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The live-event channel of an MCP resource, and who may follow it (#24551).

The channel name carries a hash of the resource URI, so the process a socket is on reads the URI back
from a record: one Redis hash per channel, ``session id -> uri``. It is gone when its last subscriber
leaves, or when no follower's socket has renewed it for ``FOLLOWER_TTL_SECONDS``; that is how every
process learns that a subscription ended. One process watches a file at a time, by a leader lease.

A subscription belongs to the caller who made it. The rule for following a channel is the read rule of
its resource, which lives beside the read routes in ``api/mcp_channel_access.py``.
"""

import hashlib
from typing import Callable

from autobot_shared.leader_lease import LeaderLease, worker_identity
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_principal_id
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_constants import TTL_5_MINUTES

logger = get_logger(__name__)

CHANNEL_PREFIX = "mcp:resource:"
RECORD_KEY_PREFIX = "autobot:mcp:resource:"
WATCH_KEY_PREFIX = RECORD_KEY_PREFIX + "watch:"
FOLLOWER_TTL_SECONDS = TTL_5_MINUTES

#: The read rule of the filesystem bridge, handed in by the API layer, which services do not import.
_file_watch_rules: list[Callable[[str], bool]] = []


def mcp_resource_channel(uri: str) -> str:
    """The one place that names the channel of a resource."""
    return f"{CHANNEL_PREFIX}{hashlib.sha256(uri.encode()).hexdigest()[:16]}"


def subscriber_key(current_user: dict, request) -> str:
    """Whom a subscription is kept for, at subscribe and unsubscribe alike: the caller's own session."""
    owner = resolve_principal_id(current_user) or current_user.get("username") or ""
    return f"{owner}:{request.session_id}"


def register_file_watch_rule(allowed: Callable[[str], bool]) -> None:
    """Say which files may be watched; asked again at each look."""
    _file_watch_rules[:] = [allowed]


def may_watch_file(path: str) -> bool:
    """False until a rule is registered."""
    return bool(_file_watch_rules) and _file_watch_rules[0](path)


def watch_lease(uri: str) -> LeaderLease:
    """The lease that makes one process the watcher of *uri*."""
    key = WATCH_KEY_PREFIX + mcp_resource_channel(uri).removeprefix(CHANNEL_PREFIX)
    return LeaderLease(
        key, label="mcp file watch", worker_id=worker_identity(unique=True), client_factory=get_async_redis_client
    )


def _record_key(channel: str) -> str:
    return RECORD_KEY_PREFIX + channel.removeprefix(CHANNEL_PREFIX)


async def record_subscriber(uri: str, session_id: str) -> bool:
    """Record that *session_id* follows *uri*. False where nothing could be written."""
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            return False
        key = _record_key(mcp_resource_channel(uri))
        pipe = redis.pipeline(transaction=True)  # never a record without its lifetime
        pipe.hset(key, session_id, uri)
        pipe.expire(key, FOLLOWER_TTL_SECONDS)
        await pipe.execute()
        return True
    except Exception as exc:
        logger.warning("Recording a resource subscription failed: %s", type(exc).__name__)
        return False


async def forget_subscriber(uri: str, session_id: str) -> None:
    """Take *session_id* off the record of *uri*."""
    try:
        redis = await get_async_redis_client(database="main")
        if redis is not None:
            await redis.hdel(_record_key(mcp_resource_channel(uri)), session_id)
    except Exception as exc:
        logger.warning("Removing a resource subscription failed: %s", type(exc).__name__)


async def forget_resource(uri: str) -> None:
    """Take the whole record of *uri* away: nobody follows it any more."""
    try:
        redis = await get_async_redis_client(database="main")
        if redis is not None:
            await redis.delete(_record_key(mcp_resource_channel(uri)))
    except Exception as exc:
        logger.warning("Removing a resource subscription failed: %s", type(exc).__name__)


async def still_followed(uri: str) -> bool:
    """False only when Redis answers that nobody follows *uri*. Does not renew the record."""
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            return True
        return bool(await redis.exists(_record_key(mcp_resource_channel(uri))))
    except Exception as exc:
        logger.debug("Looking up a resource subscription failed: %s", type(exc).__name__)
        return True


async def recorded_uri(channel: str) -> str | None:
    """The URI recorded for *channel*, or ``None``. Renews nothing: the caller has not been checked."""
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            return None
        values = await redis.hvals(_record_key(channel))
        return decode_redis_value(values[0]) if values else None
    except Exception as exc:
        logger.warning("Reading a resource subscription failed: %s", type(exc).__name__)
        return None


async def renew_followed(channels: list[str]) -> list[str]:
    """Renew the records of *channels*, in one round trip; returns the URIs they name.

    Only for channels a caller passed the read rule for.
    """
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None or not channels:
            return []
        pipe = redis.pipeline(transaction=False)
        for channel in channels:
            pipe.hvals(_record_key(channel))
            pipe.expire(_record_key(channel), FOLLOWER_TTL_SECONDS)
        replies = await pipe.execute()
        return [decode_redis_value(values[0]) for values in replies[::2] if values]
    except Exception as exc:
        logger.warning("Renewing resource subscriptions failed: %s", type(exc).__name__)
        return []
