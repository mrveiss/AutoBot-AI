# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Atomic get-or-create for graph entities, keyed by name (#18417).

The identity is a name-index key (``memory:entity_name:<sha256>``) pointing at the
entity id. Claiming the name and writing the entity document happen in ONE Lua
script, so no caller can observe a claim without its document, and a claim whose
document is gone (a deleted or crashed entity) is repaired inside the same atomic
step. The index is a dedup index, not a work claim.

Every read here RAISES on a Redis error. An unreadable lookup is never 'absent'.
"""

import hashlib
import json
import uuid
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value, delete_if_value

from .core import AutoBotMemoryGraphCore
from .owner_scope import (
    OWNER_USER_FIELD,
    SHARED_OWNER_ID,
    SYSTEM_OWNER_ID,
    UNSCOPED_ALL_USERS,
    OwnerScope,
    entity_visible,
    require_scope,
)

logger = get_logger(__name__)

ENTITY_KEY_PREFIX = "memory:entity:"


class EntityNameInUse(PermissionError):
    """The name belongs to an entity the caller may not read.

    The message is fixed on purpose: it never carries the name, so neither a response nor a
    log line built from it can act as an existence oracle (#18825).
    """

    def __init__(self) -> None:
        super().__init__("Entity name already in use")


#: KEYS[1] name index, KEYS[2] new entity document; ARGV[1] new id, ARGV[2] document
#: JSON, ARGV[3] entity key prefix. Returns the id that owns the name afterwards.
CLAIM_AND_WRITE_LUA = """
local existing = redis.call('GET', KEYS[1])
-- ARGV[3] .. existing builds a key inside the script: not Redis-Cluster-safe; no cluster is used.
if existing and redis.call('EXISTS', ARGV[3] .. existing) == 1 then
    -- one claimed for deletion no longer owns the name (#23904)
    if redis.call('JSON.GET', ARGV[3] .. existing, '$.metadata.deleting') == '[]' then
        return existing
    end
end
redis.call('SET', KEYS[1], ARGV[1])
redis.call('JSON.SET', KEYS[2], '$', ARGV[2])
return ARGV[1]
"""


def name_index_key(name: str) -> str:
    """Redis key of the name -> entity-id index (case and edge whitespace are not identity)."""
    digest = hashlib.sha256(name.strip().casefold().encode("utf-8")).hexdigest()
    return f"memory:entity_name:{digest}"


def entity_is_claimed(entity: Dict[str, Any]) -> bool:
    """True when a chat delete has claimed *entity*: it is going, and no name may lead to it (#23904)."""
    return isinstance((entity.get("metadata") or {}).get("deleting"), str)


async def indexed_entity(graph: AutoBotMemoryGraphCore, name: str) -> Dict[str, Any] | None:
    """The entity the name index points at, or None (also when it is claimed). Redis errors raise."""
    claimed = await graph.redis_client.get(name_index_key(name))
    if not claimed:
        return None
    entity = await graph.redis_client.json().get(f"{ENTITY_KEY_PREFIX}{decode_redis_value(claimed)}")
    return None if entity and entity_is_claimed(entity) else entity


async def adopt_legacy_entity(graph: AutoBotMemoryGraphCore, name: str) -> Dict[str, Any] | None:
    """Index an exact-name entity that predates the index. The lookup is strict: it raises."""
    # Name-index maintenance, not a read for a caller: the owner check happens in get_or_create.
    legacy = await graph.get_entity(entity_name=name, strict=True, owner=UNSCOPED_ALL_USERS)
    if not legacy or legacy.get("_resolution") != "exact" or entity_is_claimed(legacy):
        return None
    await graph.redis_client.set(name_index_key(name), legacy["id"], nx=True)
    return await indexed_entity(graph, name) or legacy


async def claim_and_write(graph: AutoBotMemoryGraphCore, name: str, entity: Dict[str, Any]) -> str:
    """Atomically claim ``name`` and write ``entity``; returns the id that owns the name."""
    owner = await graph.redis_client.eval(
        CLAIM_AND_WRITE_LUA,
        2,
        name_index_key(name),
        f"{ENTITY_KEY_PREFIX}{entity['id']}",
        entity["id"],
        json.dumps(entity),
        ENTITY_KEY_PREFIX,
    )
    return decode_redis_value(owner)


async def get_or_create(
    graph: AutoBotMemoryGraphCore,
    entity_type: str,
    name: str,
    observations: List[str],
    metadata: Dict[str, Any] | None,
    tags: List[str] | None,
    owner: OwnerScope,
) -> tuple[Dict[str, Any], bool]:
    """Return ``(entity, created)``; see ``AutoBotMemoryGraph.get_or_create_entity``.

    #18825: names are globally unique, so an existing entity the caller may not read is
    never returned -- that would be a cross-owner read through the name index.
    """
    graph._validate_entity_inputs(entity_type, name)
    existing = await indexed_entity(graph, name) or await adopt_legacy_entity(graph, name)
    if existing:
        _require_readable(existing, owner)
        return existing, False
    entity_id = str(uuid.uuid4())
    entity_metadata = graph._prepare_entity_metadata(metadata, tags, owner)
    entity = graph._build_entity_document(entity_id, entity_type, name, observations, entity_metadata, owner)
    winner_id = await claim_and_write(graph, name, entity)
    if winner_id != entity_id:
        winner = await graph.redis_client.json().get(f"{ENTITY_KEY_PREFIX}{winner_id}")
        if winner is None:
            raise RuntimeError(f"Entity {name!r} changed while being created; retry")
        _require_readable(winner, owner)
        return winner, False
    if graph.knowledge_base:
        await graph._generate_entity_embedding(entity_id, entity)
    logger.info("Created entity of type %s with ID %s", entity_type, entity_id[:8] + "...")
    return entity, True


def _require_readable(existing: Dict[str, Any], owner: OwnerScope) -> None:
    """Refuse to hand back (or reveal) an entity that belongs to someone else. #18825."""
    # A platform writer re-finding its own pre-#18825 (ownerless) entity is idempotence, not a leak.
    legacy_platform = not existing.get(OWNER_USER_FIELD) and owner.user_id in (SHARED_OWNER_ID, SYSTEM_OWNER_ID)
    if not (legacy_platform or entity_visible(existing, owner)):
        raise EntityNameInUse()


async def release_name(graph: AutoBotMemoryGraphCore, name: str, entity_id: str) -> None:
    """Drop the name index entry, but only if it still points at ``entity_id`` (atomic)."""
    await delete_if_value(graph.redis_client, name_index_key(name), entity_id)


async def strict_search_by_name(
    graph: AutoBotMemoryGraphCore, name: str, limit: int, *, owner: Any
) -> List[Dict[str, Any]]:
    """Name candidates for ``get_entity(strict=True)``. Redis errors raise, never read as 'none'.

    RediSearch first; if the index is unavailable, a full key scan. Both paths raise when
    Redis itself is unreachable, so only a genuine absence returns an empty list.
    """
    from .queries import _is_entity_valid

    require_scope(owner)
    try:
        query = graph._build_redis_search_query(name, None, None, None, owner)  # raises if owner omitted (#18825)
        hits = await graph._execute_redis_search(query, limit)
        return [e for e in hits if _is_entity_valid(e) and entity_visible(e, owner)]
    except Exception as search_error:
        logger.warning("RediSearch unavailable for strict lookup, scanning keys: %s", search_error)
    folded = name.strip().casefold()
    found: List[Dict[str, Any]] = []
    async for key in graph.redis_client.scan_iter(match=f"{ENTITY_KEY_PREFIX}*"):
        doc = await graph.redis_client.json().get(key)
        if (
            doc
            and str(doc.get("name", "")).strip().casefold() == folded
            and _is_entity_valid(doc)
            and entity_visible(doc, owner)
        ):
            found.append(doc)
    return found
