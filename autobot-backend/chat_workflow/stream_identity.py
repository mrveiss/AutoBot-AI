# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Carry a streamed reply's id and creation time into the persisted batch (#21846).

Streaming chunks are never persisted; the completed reply is rebuilt from the
accumulated text. Without help it got a fresh uuid and the persist-time clock,
so a reload could not be matched to what was streamed. The first ``response``
chunk of each streamed segment leaves an internal ``segment_complete`` marker (already
skipped by the persister) holding the streamed ``message_id`` and chunk time.
"""

from __future__ import annotations

from typing import Any, Iterable

from async_chat_workflow import WorkflowMessage

_MARKER_TYPE = "segment_complete"
USAGE_COMPLETED_TYPE = "usage"


def stream_identity_marker(chunk: Any, iteration: int, existing: list) -> WorkflowMessage | None:
    """Marker for the first streamed ``response`` chunk of a message id (not already in *existing*), else None."""
    meta = getattr(chunk, "metadata", None) or {}
    message_id = meta.get("message_id")
    if not meta.get("streaming") or meta.get("display_type") != "response" or not message_id:
        return None
    if any(m.type == _MARKER_TYPE and (m.metadata or {}).get("message_id") == message_id for m in existing):
        return None
    return WorkflowMessage(
        type=_MARKER_TYPE,
        content="",
        timestamp=chunk.timestamp,
        metadata={
            "completed_type": "response",
            "message_id": message_id,
            "internal": True,
            "iteration": iteration,
            "model": meta.get("model"),  # #21881: the model that produced this chunk
            "lightweight_mode_used": bool(meta.get("lightweight_mode_used")),  # #23204: the badge outlives a reload
        },
    )


def is_stream_marker(message: dict) -> bool:
    """True for a stored identity marker: internal stream control, kept for persistence and never sent to a client."""
    return message.get("type") == _MARKER_TYPE


def stored_stream_marker(chunk: Any, iteration: int, stored: list[dict]) -> dict | None:
    """``stream_identity_marker`` for a graph's dict-shaped message list, as the dict to store (#23204).

    The graph keeps its messages as dicts and sends streaming chunks only live, so without this the marker (which the
    streaming loop appends to ``ctx.workflow_messages``) never reaches what it stores and the reply gets a fresh id.
    """
    existing = [
        WorkflowMessage(type=m["type"], content="", metadata=m.get("metadata") or {})
        for m in stored
        if m.get("type") == _MARKER_TYPE
    ]
    marker = stream_identity_marker(chunk, iteration, existing)
    return marker.to_dict() if marker else None


def stamp_lightweight(entry: dict | None, iter_messages: Iterable[WorkflowMessage]) -> None:
    """Give the iteration's reply *entry* the lightweight flag its streamed chunks carried (#23204); else nothing."""
    if entry is None or entry.get("sender") != "assistant":
        return
    if any((m.metadata or {}).get("lightweight_mode_used") for m in iter_messages if m.type == _MARKER_TYPE):
        entry["metadata"] = {**(entry.get("metadata") or {}), "lightweight_mode_used": True}


def streamed_prose_identity(iter_messages: Iterable[WorkflowMessage]) -> tuple[str | None, float | None]:
    """(message_id, created_at) of the iteration's LAST streamed reply segment, or (None, None).

    An iteration can stream several reply segments, each with its own id. The persisted reply is one message
    holding all the prose, so it takes the last segment's identity: the one a reload sorts and matches by, and the
    one that does not leave an earlier streamed segment standing next to a second copy of the same text (#21846).
    With no marker the time is ``prose_time_before`` the iteration's own steps.
    """
    iter_messages = list(iter_messages)
    found: tuple[str | None, float | None] = (None, None)
    for msg in iter_messages:
        meta = msg.metadata or {}
        if msg.type == _MARKER_TYPE and meta.get("internal") and meta.get("completed_type") == "response":
            found = (meta.get("message_id"), msg.timestamp)
    if found[1] is None:  # no streamed marker: the prose was said before the steps it introduced ran (#21904)
        found = (found[0], prose_time_before(iter_messages))
    return found


def streamed_prose_model(iter_messages: Iterable[WorkflowMessage]) -> str | None:
    """The model the iteration's LAST streamed reply segment came from (#21881), or None when none is recorded."""
    found: str | None = None
    for msg in iter_messages:
        meta = msg.metadata or {}
        if msg.type == _MARKER_TYPE and meta.get("internal") and meta.get("completed_type") == "response":
            found = meta.get("model") or found
    return found


def streamed_prose_usage(iter_messages: Iterable[WorkflowMessage]) -> dict | None:
    """The token usage the iteration's final chunk reported (#21880), or None when the provider reported none."""
    found: dict | None = None
    for msg in iter_messages:
        meta = msg.metadata or {}
        if msg.type == _MARKER_TYPE and meta.get("internal") and meta.get("completed_type") == USAGE_COMPLETED_TYPE:
            found = meta.get("usage") or found
    return found


def usage_marker(chunk: dict, model: str) -> WorkflowMessage | None:
    """Internal marker carrying a final chunk's token counts, OpenAI-shaped like every other usage reader (#21880).

    Ollama's ``prompt_eval_count`` / ``eval_count`` are mapped as ``llm_shared/providers/ollama_provider.py`` maps
    them. None when the chunk reports neither: nothing is invented.
    """
    prompt, completion = chunk.get("prompt_eval_count"), chunk.get("eval_count")
    if prompt is None and completion is None:
        return None
    usage = {
        "prompt_tokens": int(prompt or 0),
        "completion_tokens": int(completion or 0),
        "total_tokens": int(prompt or 0) + int(completion or 0),
    }
    return WorkflowMessage(
        type=_MARKER_TYPE,
        content="",
        metadata={"completed_type": USAGE_COMPLETED_TYPE, "internal": True, "usage": usage, "model": model},
    )


def prose_time_before(iter_messages: Iterable[WorkflowMessage]) -> float | None:
    """The earliest creation time among an iteration's own messages, or None when it has none (#21904).

    An iteration's prose with no streamed marker is built at persist time, after the tool steps it introduced ran.
    Stamped at the earliest of those steps instead, it sorts before them, as it was said before they ran.
    """
    times = [m.timestamp for m in iter_messages if m.type != _MARKER_TYPE and m.timestamp]
    return min(times) if times else None
