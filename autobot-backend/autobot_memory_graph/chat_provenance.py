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
the entity stays and loses the reference. The relations it wrote go too; another owner's
relations are left alone. The decisions are Lua scripts (``chat_scripts``), so a concurrent
writer cannot fall between a check and a delete.
The chat's own records (its conversation, session and activity entities) are one chat's by
construction; an extracted entity is not, so an older one stays.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from constants.ttl_constants import TTL_7_DAYS, TTL_24_HOURS

from . import entity_upsert
from .chat_scripts import DROP_RELATIONS_LUA, RECORD_WRITER_LUA, RELEASE_ENTITY_LUA
from .core import AutoBotMemoryGraphCore
from .owner_scope import OWNER_USER_FIELD
from .property_graph import _adj_out_all_key, _deserialize_props, _edge_key

logger = get_logger(__name__)

WRITER_CHATS = "writer_chats"
SHARED_WRITERS = "shared_writers"
#: Types that record one chat's own life, so their ``session_id`` alone proves who wrote them.
_CHAT_OWN_TYPES = frozenset(
    {"conversation", "chat_session", "terminal_activity", "file_activity", "browser_activity", "desktop_activity"}
)
#: Never removed with a chat: a user, and the records of their credentials (#17038).
_NEVER_REMOVED_TYPES = frozenset({"user", "secret", "secret_usage"})
#: Keys asked for per SCAN step, and documents fetched per pipeline.
_SCAN_BATCH = 500
#: Other chats' stranded claims finished per delete.
_STRANDED_LIMIT = 20
#: Seconds a chat's set of kept entity ids lives if the delete never gets to remove it
#: (``AUTOBOT_CHAT_KEPT_FACTS_TTL``); it must outlast the time a user takes to repeat a failed delete.
KEPT_FACTS_TTL: int = env_int_clamped("AUTOBOT_CHAT_KEPT_FACTS_TTL", TTL_24_HOURS, min_v=60, max_v=TTL_7_DAYS)


def kept_key(chat_id: str) -> str:
    """Redis key of the entity ids a deleted chat wrote that stay."""
    return f"memory:chat_kept:{chat_id}"


def chat_metadata(chat_id: str) -> Dict[str, Any]:
    """Metadata for an entity a chat is creating."""
    return {"session_id": chat_id, WRITER_CHATS: [chat_id]}


def _refers_to(metadata: Dict[str, Any], chat_id: str) -> bool:
    writers = metadata.get(WRITER_CHATS)
    named = chat_id in writers if isinstance(writers, list) else writers == chat_id
    return named or chat_id in (metadata.get("session_id"), metadata.get("deleting"))


class ChatProvenanceMixin:
    """Records which chats wrote an entity, and removes what a deleted chat alone wrote."""

    async def record_chat_writer(
        self: AutoBotMemoryGraphCore, entity: Dict[str, Any], chat_id: str | None = None
    ) -> bool:
        """Note a write to an existing *entity*: by *chat_id*, or by something that is not a chat.

        False when the entity is gone or being deleted: the write must not go ahead.
        """
        key = f"{entity_upsert.ENTITY_KEY_PREFIX}{entity['id']}"
        return bool(await self.redis_client.eval(RECORD_WRITER_LUA, 1, key, chat_id or ""))

    async def forget_chat(self: AutoBotMemoryGraphCore, chat_id: str, owner_ids: Iterable[str]) -> tuple[int, set[str]]:
        """Remove what *chat_id* alone wrote for these owner identities, and the relations it wrote.

        Another owner's relations are left alone. Returns ``(entities removed, ids of the entities it wrote
        that stay)``: shared, not provably its own, or owned by an identity not in *owner_ids*. Safe to
        repeat: a claimed entity's document goes last, so a failed run finds it again, and the kept ids are
        remembered until :meth:`discard_kept`.
        Also finishes claims an earlier delete left behind. Errors raise.
        """
        self.ensure_initialized()
        owners = {str(owner) for owner in owner_ids if owner}
        removed, kept, stranded = 0, set(), 0
        if not chat_id:
            return removed, kept
        async for _key, entity in self._documents(f"{entity_upsert.ENTITY_KEY_PREFIX}*"):
            metadata = entity.get("metadata") or {}
            if entity_upsert.entity_is_claimed(entity):  # its removal was decided when it was claimed
                if str(entity.get("type", "")).lower() in _NEVER_REMOVED_TYPES:
                    continue  # no claim on these is ever finished (#17038)
                if metadata["deleting"] == chat_id:
                    await self._finish_claim(entity)
                    removed += 1
                elif stranded < _STRANDED_LIMIT:
                    stranded += 1
                    await self._finish_stranded(entity)
                continue
            if not _refers_to(metadata, chat_id):
                continue
            outcome = await self._release(entity, chat_id) if entity.get(OWNER_USER_FIELD) in owners else "kept"
            if outcome == "remove":
                await self.remove_owned_entity(entity, owners)
                removed += 1
            elif outcome == "kept":
                kept.add(entity["id"])
        kept |= await self._drop_chat_relations(chat_id, owners)
        await self._drop_chat_links(chat_id, owners)
        self.search_cache.clear()
        return removed, kept | await self._remembered_kept(chat_id)

    async def take_back_entity(
        self: AutoBotMemoryGraphCore, entity: Dict[str, Any], chat_id: str, owner_ids: Iterable[str]
    ) -> None:
        """Remove an entity written for an already deleted chat, claiming it first.

        If the removal then fails, the claim is finished by a later chat delete.
        """
        if await self._release(entity, chat_id) == "remove":
            await self.remove_owned_entity(entity, owner_ids)

    async def discard_kept(self: AutoBotMemoryGraphCore, chat_id: str) -> None:
        """Forget the kept ids of a chat that is gone and whose delete has been answered."""
        await self.redis_client.delete(kept_key(chat_id))

    async def _remembered_kept(self: AutoBotMemoryGraphCore, chat_id: str) -> set[str]:
        """The ids this chat gave up in any attempt, of entities that still exist."""
        members = await self.redis_client.smembers(kept_key(chat_id))
        keys = [f"{entity_upsert.ENTITY_KEY_PREFIX}{decode_redis_value(member)}" for member in members]
        return {document["id"] for _key, document in await self._fetch(keys)}

    async def _finish_claim(self: AutoBotMemoryGraphCore, entity: Dict[str, Any]) -> None:
        """Remove an entity already claimed for deletion; repeating it beside a running delete is harmless."""
        await self.remove_owned_entity(entity, [entity.get(OWNER_USER_FIELD)])

    async def _finish_stranded(self: AutoBotMemoryGraphCore, entity: Dict[str, Any]) -> None:
        """Another delete's claim: a failure is logged, and does not fail this chat's delete."""
        try:
            await self._finish_claim(entity)
        except Exception as exc:
            logger.error("Could not finish removing claimed entity %s (%s)", entity.get("id"), type(exc).__name__)

    async def _release(self: AutoBotMemoryGraphCore, entity: Dict[str, Any], chat_id: str) -> str:
        """Decide and act on one entity in one step: 'remove' (claimed for deletion), 'kept' or 'none'."""
        outcome = await self.redis_client.eval(
            RELEASE_ENTITY_LUA,
            3,
            f"{entity_upsert.ENTITY_KEY_PREFIX}{entity['id']}",
            entity_upsert.name_index_key(entity["name"]),
            kept_key(chat_id),
            chat_id,
            entity["id"],
            json.dumps(sorted(_CHAT_OWN_TYPES)),
            json.dumps(sorted(_NEVER_REMOVED_TYPES)),
            KEPT_FACTS_TTL,
        )
        return decode_redis_value(outcome)

    async def _documents(self: AutoBotMemoryGraphCore, pattern: str):
        """``(key, document)`` for every key matching *pattern*, fetched a batch per round trip."""
        batch: list = []
        async for key in self.redis_client.scan_iter(match=pattern, count=_SCAN_BATCH):
            batch.append(key)
            if len(batch) >= _SCAN_BATCH:
                for pair in await self._fetch(batch):
                    yield pair
                batch = []
        for pair in await self._fetch(batch):
            yield pair

    async def _fetch(self: AutoBotMemoryGraphCore, keys: list) -> list:
        if not keys:
            return []
        pipe = self.redis_client.pipeline(transaction=False)
        for key in keys:
            pipe.json().get(key)
        return [(key, document) for key, document in zip(keys, await pipe.execute()) if document]

    async def remove_owned_entity(
        self: AutoBotMemoryGraphCore, entity: Dict[str, Any], owner_ids: Iterable[str]
    ) -> None:
        """Delete one entity by id, its relations at both ends, its name claim and its property-graph node.

        By id, unlike ``delete_entity``: names are not unique, and an owner may only remove their own.
        The document goes last.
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

    async def _drop_relations(self: AutoBotMemoryGraphCore, key: Any, *matchers: Dict[str, Any]) -> None:
        """Remove, in one step, the relations of one adjacency list that any matcher describes."""
        await self.redis_client.eval(DROP_RELATIONS_LUA, 1, key, json.dumps(matchers))

    async def _relations_under(self: AutoBotMemoryGraphCore, key: Any) -> list[Dict[str, Any]]:
        return (await self.redis_client.json().get(key) or {}).get("relations") or []

    async def _detach(self: AutoBotMemoryGraphCore, entity_id: str) -> None:
        """Remove every relation from or to an entity being deleted, including the copy the other end holds."""
        for own, mirror, end, back in (("out", "in", "to", "from"), ("in", "out", "from", "to")):
            key = f"memory:relations:{own}:{entity_id}"
            for relation in await self._relations_under(key):
                await self._drop_relations(f"memory:relations:{mirror}:{relation[end]}", {back: entity_id})
            await self.redis_client.delete(key)

    async def _drop_chat_links(self: AutoBotMemoryGraphCore, chat_id: str, owners: set) -> None:
        """Remove the links made with the chat id itself as a node (activity and secret links).

        Only the owner's: a chat id that is someone else's entity is left alone, and so is a link
        whose other end belongs to someone else.
        """
        node = await self.redis_client.json().get(f"{entity_upsert.ENTITY_KEY_PREFIX}{chat_id}")
        if node and node.get(OWNER_USER_FIELD) not in owners:
            return
        for own, mirror, end, back in (("out", "in", "to", "from"), ("in", "out", "from", "to")):
            key = f"memory:relations:{own}:{chat_id}"
            for relation in await self._relations_under(key):
                other = await self.redis_client.json().get(f"{entity_upsert.ENTITY_KEY_PREFIX}{relation[end]}")
                if other and other.get(OWNER_USER_FIELD) not in owners:
                    continue
                await self._drop_relations(f"memory:relations:{mirror}:{relation[end]}", {back: chat_id})
                await self._drop_relations(key, {end: relation[end]})

    async def _ends_of_others(self: AutoBotMemoryGraphCore, owners: set, *entity_ids: str) -> set[str]:
        """The ids of a relation's existing ends when every one of them is someone else's, else none."""
        ends = [
            document for _key, document in await self._fetch([entity_upsert.ENTITY_KEY_PREFIX + i for i in entity_ids])
        ]
        if any(end.get(OWNER_USER_FIELD) in owners for end in ends):
            return set()
        return {end["id"] for end in ends}

    async def _drop_chat_relations(self: AutoBotMemoryGraphCore, chat_id: str, owners: set) -> set[str]:
        """Remove the relations this chat wrote, wherever they start; no entity is touched.

        A relation between entities that are all someone else's is left alone; returns the ids of those entities.
        """
        prefix, others = "memory:relations:out:", set()
        async for key, document in self._documents(f"{prefix}*"):
            written = [r for r in document.get("relations") or [] if _written_by(r, chat_id)]
            if not written:
                continue
            from_id = decode_redis_value(key)[len(prefix) :]
            # The mirrors and the property graph first: the outgoing copy is what a retry finds them by.
            for relation in written:
                to_id = relation["to"]
                if left := await self._ends_of_others(owners, from_id, to_id):
                    others |= left
                    continue
                await self._drop_relations(
                    f"memory:relations:in:{to_id}", {"from": from_id, "created_at": relation["created_at"]}
                )
                await self._drop_property_edges(from_id, to_id, chat_id)
                await self._drop_relations(key, {"chat": chat_id, "to": to_id})
        return others

    async def _drop_property_edges(self: AutoBotMemoryGraphCore, from_id: str, to_id: str, chat_id: str) -> None:
        """Remove the property-graph copies of the edges *chat_id* wrote from *from_id* to *to_id*."""
        store = self.graph
        for member in await self.redis_client.smembers(_adj_out_all_key(from_id)):
            relation, edge_id = decode_redis_value(member).split("\x00", 1)
            edge = _deserialize_props(await self.redis_client.hgetall(_edge_key(edge_id)) or {})
            if edge.get("session_id") == chat_id and edge.get("to") == to_id:
                await store._unlink_edge(edge_id, relation, from_id)


def _written_by(relation: Dict[str, Any], chat_id: str) -> bool:
    return (relation.get("metadata") or {}).get("session_id") == chat_id
