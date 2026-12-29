# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Redis storage layer for the code source registry (#1133).

Uses the analytics Redis database (DB 11) with keys:
  code_source:{id}       — JSON-serialised CodeSource
  code_sources:index     — Set of all source IDs
"""

from pathlib import Path
from typing import List

from autobot_shared.error_boundaries.types import PassThroughError
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value

from .source_models import CodeSource, SourceAccess
from .source_paths import holds_foreign_clone

logger = get_logger(__name__)

_SOURCES_KEY_PREFIX = "code_source:"
_SOURCES_INDEX_KEY = "code_sources:index"


class RegistryUnavailable(PassThroughError, RuntimeError):
    """The source registry (Redis) could not be reached.

    Never raised to mean "no such source" -- that is a legitimate empty
    result. Raised only when the store itself failed, so a caller (an
    orphan detector, in particular) cannot mistake a fault for "this id
    genuinely has no record" (#17039 review, #17050).

    A ``PassThroughError``: ``with_error_handling`` lets it reach the app-level
    503 handler instead of converting it into a generic 500 (#17982).
    """


async def save_source(source: CodeSource) -> bool:
    """Persist a CodeSource to Redis.

    Stores JSON at code_source:{id} and adds the ID to the index set.
    Returns True on success, False if Redis is unavailable.
    """
    redis = await get_async_redis_client(database="analytics")
    if redis is None:
        logger.error("Redis unavailable; cannot save source %s", source.id)
        return False
    key = f"{_SOURCES_KEY_PREFIX}{source.id}"
    await redis.set(key, source.model_dump_json())
    await redis.sadd(_SOURCES_INDEX_KEY, source.id)
    return True


# update_source is an alias — re-saving overwrites the existing record
update_source = save_source


async def get_source(source_id: str) -> CodeSource | None:
    """Retrieve a CodeSource by ID. Returns None only if there is no such source.

    Raises ``RegistryUnavailable`` when the registry itself cannot be reached
    (#17982). It used to return None there, which a caller reads as "no such
    source" -- so a worker that could not build its Redis client refused every
    scan with a message asserting the id was unknown.
    """
    redis = await get_async_redis_client(database="analytics")
    if redis is None:
        raise RegistryUnavailable("source registry (Redis) is unavailable")
    key = f"{_SOURCES_KEY_PREFIX}{source_id}"
    data = await redis.get(key)
    if data is None:
        return None
    return CodeSource.model_validate_json(decode_redis_value(data))


async def get_source_or_none_if_unreadable(source_id: str) -> CodeSource | None:
    """``get_source`` for DECORATION only: an unreadable registry yields None, logged.

    For callers that can render without the source (a project list's summary
    card). Anything that acts on the source must call ``get_source`` and let
    ``RegistryUnavailable`` propagate (#17982).
    """
    try:
        return await get_source(source_id)
    except RegistryUnavailable:
        logger.warning("source %s omitted: the source registry is unavailable", source_id)
        return None


def _is_visible(source: CodeSource, owner_id: str | None) -> bool:
    """Return True if the source should appear in the list for owner_id."""
    if owner_id is None:
        return True
    if source.owner_id is None:
        # Unowned/legacy or service-created source — there is no owner to gate
        # against, so access is controlled solely by the caller's admin role
        # (#12358). Prevents the ownership check from hiding pre-ownership sources.
        return True
    if source.owner_id == owner_id:
        return True
    if source.access == SourceAccess.PUBLIC:
        return True
    if source.access == SourceAccess.SHARED and owner_id in source.shared_with:
        return True
    return False


async def list_sources(owner_id: str | None = None) -> List[CodeSource]:
    """Return all accessible code sources, optionally scoped to owner_id."""
    redis = await get_async_redis_client(database="analytics")
    if redis is None:
        return []
    raw_ids = await redis.smembers(_SOURCES_INDEX_KEY)
    sources: List[CodeSource] = []
    for raw in raw_ids:
        sid = decode_redis_value(raw)
        source = await get_source(sid)
        if source is not None and _is_visible(source, owner_id):
            sources.append(source)
    return sources


async def sources_with_checkout() -> List[CodeSource]:
    """Every registered source whose own checkout is on disk, for background work that has no caller.

    A record that points at another source's checkout is left out (#12358).
    """
    candidates = [s for s in await list_sources() if s.clone_path and Path(s.clone_path).is_dir()]
    return [s for s in candidates if not holds_foreign_clone(s)]


async def registered_source_ids() -> set[str]:
    """Every currently-registered source id, read directly from the index set.

    Raises ``RegistryUnavailable`` rather than returning an empty set when
    Redis can't be reached -- a caller checking "is this id known" must be
    able to tell a genuinely-empty registry apart from one it couldn't read.
    Membership-only, no per-id deserialisation: a single record's fetch
    failing (a blip, not an outage) can never drop its id from this set.
    """
    redis = await get_async_redis_client(database="analytics")
    if redis is None:
        raise RegistryUnavailable("source registry (Redis) is unavailable")
    raw_ids = await redis.smembers(_SOURCES_INDEX_KEY)
    return {decode_redis_value(raw) for raw in raw_ids}


async def delete_source(source_id: str) -> bool:
    """Delete a CodeSource from Redis.

    Removes the key and clears the source from the index set.
    Returns True on success, False if Redis is unavailable.
    """
    redis = await get_async_redis_client(database="analytics")
    if redis is None:
        return False
    key = f"{_SOURCES_KEY_PREFIX}{source_id}"
    await redis.delete(key)
    await redis.srem(_SOURCES_INDEX_KEY, source_id)
    return True
