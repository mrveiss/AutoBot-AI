# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which chat a saved trajectory belongs to, and how one chat's rows are deleted (#23894).

A chat turn records its session in the action sequence (``chat_workflow/trajectory_context.py``).
``capture`` also stores it as metadata, so a ``where`` filter deletes those rows. Older rows have
it only inside the action sequence, so the chat rows are read page by page to find them.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Mapping, Sequence

from utils.chroma_paging import gather_pages

#: Every chat capture sets this strategy (``chat_workflow/trajectory_context.py``).
_CHAT_ROWS = {"strategy": {"$eq": "chat"}}
#: Passes over the older rows before the delete is reported as failed.
_MAX_PASSES = 8


def chat_session_of(action_sequence: Sequence[Any]) -> str:
    """The chat session an action sequence names, or ``""`` when it names none."""
    for action in action_sequence:
        if isinstance(action, Mapping) and action.get("session_id"):
            return str(action["session_id"])
    return ""


def _stored_session(metadata: Mapping[str, Any] | None) -> str:
    try:
        actions = json.loads((metadata or {}).get("action_sequence_json") or "[]")
    except (TypeError, ValueError):
        return ""
    return chat_session_of(actions) if isinstance(actions, list) else ""


def _matching_ids(rows: Mapping[str, Any], session_id: str) -> list:
    return [rid for rid, meta in zip(rows["ids"], rows["metadatas"]) if _stored_session(meta) == session_id]


async def _delete_tagged(collection: Any, session_id: str) -> int:
    where = {"session_id": {"$eq": session_id}}
    ids = (await gather_pages(collection.get, where=where, include=[]))["ids"]
    if ids:
        await collection.delete(where=where)
    return len(ids)


async def _delete_untagged(collection: Any, session_id: str) -> int:
    """Delete older rows, repeating until two passes in a row agree that none is left.

    Pages are read by offset, so a delete elsewhere during a pass can move a row past the page
    boundary unseen. One empty pass therefore proves nothing: the next must also find nothing and
    still hold every row the one before it saw.
    """
    deleted, previous = 0, None
    for _ in range(_MAX_PASSES):
        rows = await gather_pages(collection.get, where=_CHAT_ROWS, include=["metadatas"])
        ids = await asyncio.to_thread(_matching_ids, rows, session_id)  # JSON parsing, off the loop
        if ids:
            await collection.delete(ids=ids)
            deleted, previous = deleted + len(ids), None
            continue
        seen = set(rows["ids"])
        if previous is not None and previous <= seen:
            return deleted
        previous = seen
    raise RuntimeError("past questions kept changing; their deletion is not confirmed")


async def delete_session_rows(collection: Any, session_id: str) -> int:
    """Delete the trajectories recorded for exactly *session_id*; returns how many."""
    if not session_id:
        raise ValueError("session_id cannot be empty")
    return await _delete_tagged(collection, session_id) + await _delete_untagged(collection, session_id)
