# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which chats wrote a memory-graph entity, and forgetting a deleted chat (#23904).

``metadata.writer_chats`` lists every chat that wrote an entity. It is set only when a chat
CREATES the entity, so where it exists it is complete. ``metadata.shared_writers`` marks an
entity something else also wrote: a person, another source, or a chat that found it already
there. Entities written before this carry neither, only the creating chat's ``session_id``.

A deleted chat takes: its owner's entities that it alone wrote. Where that cannot be shown,
the entity stays and loses the reference. The chat's own records (its conversation, session
and activity entities) are one chat's by construction; an extracted entity is not, so an
older one stays.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value

from . import entity_upsert
from .core import AutoBotMemoryGraphCore
from .owner_scope import OWNER_USER_FIELD
from .property_graph import _adj_out_all_key, _deserialize_props, _edge_key

logger = get_logger(__name__)

WRITER_CHATS = "writer_chats"
SHARED_WRITERS = "shared_writers"
_IS_SHARED = True  # the flag value, named so the TTL guard does not read a positional ``True`` as seconds
#: Types that record one chat's own life, so their ``session_id`` alone proves who wrote them.
_CHAT_OWN_TYPES = frozenset(
    {"conversation", "chat_session", "terminal_activity", "file_activity", "browser_activity", "desktop_activity"}
)
#: Never removed with a chat: a user, and the records of their credentials (#17038).
_NEVER_REMOVED_TYPES = frozenset({"user", "secret", "secret_usage"})


def chat_metadata(chat_id: str) -> Dict[str, Any]:
    """Metadata for an entity a chat is creating."""
    return {"session_id": chat_id, WRITER_CHATS: [chat_id]}


def _refers_to(metadata: Dict[str, Any], chat_id: str) -> bool:
    return metadata.get("session_id") == chat_id or chat_id in (metadata.get(WRITER_CHATS) or [])


def only_this_chat(entity: Dict[str, Any], chat_id: str) -> bool:
    """True when it can be shown that nothing but *chat_id* wrote *entity*."""
    metadata = entity.get("metadata") or {}
    entity_type = str(entity.get("type", "")).casefold()
    if entity_type in _NEVER_REMOVED_TYPES or metadata.get(SHARED_WRITERS):
        return False
    writers = metadata.get(WRITER_CHATS)
    if writers is not None:
        return set(writers) == {chat_id}
    return entity_type in _CHAT_OWN_TYPES and metadata.get("session_id") == chat_id


class ChatProvenanceMixin:
    """Records which chats wrote an entity, and removes what a deleted chat alone wrote."""

    async def record_chat_writer(
        self: AutoBotMemoryGraphCore, entity: Dict[str, Any], chat_id: str | None = None
    ) -> None:
        """Note a write to an existing *entity*: by *chat_id*, or by something that is not a chat."""
        key = f"{entity_upsert.ENTITY_KEY_PREFIX}{entity['id']}"
        stored = await self.redis_client.json().get(key)
        if not stored:
            return
        metadata = stored.get("metadata") or {}
        writers = metadata.get(WRITER_CHATS)
        if chat_id and writers is not None:
            if chat_id not in writers:
                await self.redis_client.json().arrappend(key, f"$.metadata.{WRITER_CHATS}", chat_id)
        elif not chat_id or metadata.get("session_id") != chat_id:
            await self.redis_client.json().set(key, f"$.metadata.{SHARED_WRITERS}", _IS_SHARED)

    async def forget_chat(self: AutoBotMemoryGraphCore, chat_id: str, owner_ids: Iterable[str]) -> int:
        """Remove what *chat_id* alone wrote for these owner identities; the number of entities removed.

        Safe to repeat: an entity's document goes last, so a failed run finds it again. Errors raise.
        """
        self.ensure_initialized()
        owners = {str(owner) for owner in owner_ids if owner}
        if not chat_id or not owners:
            return 0
        removed = 0
        async for key in self.redis_client.scan_iter(match=f"{entity_upsert.ENTITY_KEY_PREFIX}*"):
            entity = await self.redis_client.json().get(key)
            if not entity or entity.get(OWNER_USER_FIELD) not in owners:
                continue
            if not _refers_to(entity.get("metadata") or {}, chat_id):
                continue
            if only_this_chat(entity, chat_id):
                await self.remove_owned_entity(entity, owners)
                removed += 1
            else:
                await self._drop_chat_reference(key, entity["metadata"], chat_id)
        await self._drop_chat_relations(chat_id, owners)
        await self._detach(chat_id)  # activity and secret links use the chat id itself as their source
        self.search_cache.clear()
        return removed

    async def remove_owned_entity(
        self: AutoBotMemoryGraphCore, entity: Dict[str, Any], owner_ids: Iterable[str]
    ) -> None:
        """Delete one entity by id, its relations at both ends, its name claim and its property-graph node.

        By id, unlike ``delete_entity``: names are not unique, and an owner may only remove their own.
        """
        if entity.get(OWNER_USER_FIELD) not in set(owner_ids):
            raise PermissionError("the entity belongs to someone else")
        entity_id = entity["id"]
        await self._detach(entity_id)
        await self.graph.delete_node(entity_id)
        await entity_upsert.release_name(self, entity["name"], entity_id)
        await self.redis_client.delete(f"{entity_upsert.ENTITY_KEY_PREFIX}{entity_id}")
        self.embedding_cache.pop(entity_id, None)
        self.search_cache.clear()

    async def _drop_chat_reference(
        self: AutoBotMemoryGraphCore, key: Any, metadata: Dict[str, Any], chat_id: str
    ) -> None:
        """An entity that stays no longer names the deleted chat.

        A complete writer list stays complete without it, so the last remaining chat still takes the entity.
        """
        others = [chat for chat in metadata.get(WRITER_CHATS) or [] if chat != chat_id]
        if metadata.get(WRITER_CHATS) is not None:
            await self.redis_client.json().set(key, f"$.metadata.{WRITER_CHATS}", others)
        if metadata.get("session_id") == chat_id:
            await self.redis_client.json().set(key, "$.metadata.session_id", others[0] if others else None)

    async def _drop_relations(
        self: AutoBotMemoryGraphCore, key: Any, unwanted: Callable[[Dict[str, Any]], bool]
    ) -> list[Dict[str, Any]]:
        """Remove the relations of one adjacency list that *unwanted* picks, and return them."""
        data = await self.redis_client.json().get(key)
        relations = (data or {}).get("relations") or []
        dropped = [relation for relation in relations if unwanted(relation)]
        if dropped:
            kept = [relation for relation in relations if not unwanted(relation)]
            await self.redis_client.json().set(key, "$.relations", kept)
        return dropped

    async def _detach(self: AutoBotMemoryGraphCore, node_id: str) -> None:
        """Remove every relation from or to *node_id*, including the copy the other end holds."""
        for own, mirror, end in (("out", "in", "to"), ("in", "out", "from")):
            key = f"memory:relations:{own}:{node_id}"
            data = await self.redis_client.json().get(key)
            for relation in (data or {}).get("relations") or []:
                back = "from" if end == "to" else "to"
                await self._drop_relations(
                    f"memory:relations:{mirror}:{relation[end]}", lambda r, b=back: r.get(b) == node_id
                )
            await self.redis_client.delete(key)

    async def _drop_chat_relations(self: AutoBotMemoryGraphCore, chat_id: str, owners: set) -> None:
        """Remove the relations this chat wrote between entities that stay."""
        prefix = "memory:relations:out:"
        async for key in self.redis_client.scan_iter(match=f"{prefix}*"):
            from_id = decode_redis_value(key)[len(prefix) :]
            source = await self.redis_client.json().get(f"{entity_upsert.ENTITY_KEY_PREFIX}{from_id}")
            if not source or source.get(OWNER_USER_FIELD) not in owners:
                continue
            # The mirrors and the property graph first: the outgoing copy is what a retry finds them by.
            data = await self.redis_client.json().get(key)
            written = [r for r in (data or {}).get("relations") or [] if _written_by(r, chat_id)]
            for relation in written:
                await self._drop_relations(
                    f"memory:relations:in:{relation['to']}",
                    lambda r, made=relation: r.get("from") == from_id and r.get("created_at") == made["created_at"],
                )
            if written:
                await self._drop_property_edges(from_id, chat_id)
                await self._drop_relations(key, lambda r: _written_by(r, chat_id))

    async def _drop_property_edges(self: AutoBotMemoryGraphCore, from_id: str, chat_id: str) -> None:
        """Remove the property-graph copies of the edges *chat_id* wrote from *from_id*."""
        store = self.graph
        for member in await self.redis_client.smembers(_adj_out_all_key(from_id)):
            _relation, edge_id = decode_redis_value(member).split("\x00", 1)
            raw = await self.redis_client.hgetall(_edge_key(edge_id))
            if raw and _deserialize_props(raw).get("session_id") == chat_id:
                await store.delete_edge(edge_id)


def _written_by(relation: Dict[str, Any], chat_id: str) -> bool:
    return (relation.get("metadata") or {}).get("session_id") == chat_id
