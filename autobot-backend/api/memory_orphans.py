# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which conversation entries point at a chat that is gone (#547, #13840).

Split out of ``api.memory``. Every read here is read only, so a dry run writes nothing.
"""

from typing import Dict, List, NamedTuple

from fastapi import HTTPException, Request

from autobot_memory_graph import AutoBotMemoryGraph
from autobot_memory_graph.owner_scope import UNSCOPED_ALL_USERS
from knowledge.serving import is_servable

ORPHAN_SCAN_LIMIT = 1000


class MemoryOrphanScan(NamedTuple):
    """One pass over the conversation entries."""

    entities: List[Dict]
    active_sessions: int
    orphaned: List[Dict]
    truncated: bool


async def _live_session_ids(request: Request) -> set:
    """Ids of every chat file and terminal log. A failed read raises; no chats at all is refused."""
    from utils.chat_utils import get_chat_history_manager

    chat_manager = get_chat_history_manager(request)
    if chat_manager is None:
        raise HTTPException(status_code=500, detail="Chat history manager not available")

    chat_ids = {entry["chatId"] for entry in await chat_manager.list_session_ids()}
    if not chat_ids:
        raise HTTPException(
            status_code=409,
            detail="No chats were listed although conversation entries exist; nothing is treated as orphaned",
        )
    return chat_ids | await chat_manager.list_terminal_log_ids()


def _is_orphan(entity: Dict, live_ids: set) -> bool:
    """An entry that names a chat which is gone. Migrated entries are never orphans."""
    metadata = entity.get("metadata") or {}
    session_id = metadata.get("session_id")
    return bool(session_id) and not metadata.get("migrated_from") and session_id not in live_ids


async def scan_memory_orphans(memory_graph: AutoBotMemoryGraph, request: Request) -> MemoryOrphanScan:
    """Read the conversation entries and pick out those whose chat is gone."""
    # One more than the limit, and unfiltered: only then does the count say whether the cap left entries out.
    found = await memory_graph.search_entities(
        query="*",
        entity_type="CONVERSATION",
        limit=ORPHAN_SCAN_LIMIT + 1,
        include_expired=True,
        owner=UNSCOPED_ALL_USERS,
        strict=True,
    )
    truncated = len(found) > ORPHAN_SCAN_LIMIT
    entities = [entity for entity in found[:ORPHAN_SCAN_LIMIT] if is_servable(entity)]
    if not entities:
        return MemoryOrphanScan([], 0, [], truncated)

    live_ids = await _live_session_ids(request)
    orphaned = [entity for entity in entities if _is_orphan(entity, live_ids)]
    return MemoryOrphanScan(entities, len(live_ids), orphaned, truncated)
