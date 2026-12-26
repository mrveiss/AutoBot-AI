# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which chat a saved trajectory belongs to (#23894).

A chat turn records its session in the action sequence (``chat_workflow/trajectory_context.py``),
not in a metadata field of its own, so it is read from there.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from utils.chroma_paging import gather_pages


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


async def delete_session_rows(collection: Any, session_id: str) -> int:
    """Delete the trajectories recorded for exactly *session_id*; returns how many.

    Every row is read: the session id is inside a JSON string, which a ``where`` filter cannot search.
    """
    if not session_id:
        raise ValueError("session_id cannot be empty")
    rows = await gather_pages(collection.get, include=["metadatas"])
    ids = [rid for rid, meta in zip(rows["ids"], rows["metadatas"]) if _stored_session(meta) == session_id]
    if ids:
        await collection.delete(ids=ids)
    return len(ids)
