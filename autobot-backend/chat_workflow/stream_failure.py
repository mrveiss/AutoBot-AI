# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An error inside the model's stream ends the chat turn; the answer so far is kept, marked incomplete (#24603).

The chat workflow reads the model's stream itself, so an ``{"error": ...}`` line used to be skipped and the turn
ended as a complete answer with half the text, or with none. The failed pass leaves an internal marker among the
turn's messages: it stops the tool continuation and marks the stored reply.
"""

from __future__ import annotations

from typing import Any, Iterable

from async_chat_workflow import WorkflowMessage
from autobot_shared.logging_manager import get_logger
from chat_workflow.stream_identity import stamp_lightweight
from llm_shared.models import INCOMPLETE_FINISH_REASON
from services.llm_default_route import user_error_text
from utils.async_stream_processor import ollama_error_of

logger = get_logger(__name__)

_MARKER_TYPE = "segment_complete"  # internal stream control: kept for persistence, never stored as a message


def _is_failure(message: Any) -> bool:
    """True for the marker a failed pass leaves."""
    completed = (getattr(message, "metadata", None) or {}).get("completed_type")
    return getattr(message, "type", "") == _MARKER_TYPE and completed == INCOMPLETE_FINISH_REASON


def stream_failed(messages: Iterable[Any], iteration: int) -> bool:
    """True when the model's stream of *iteration* reported an error."""
    return any(_is_failure(m) and m.metadata.get("iteration") == iteration for m in messages)


def failed_stream_items(chunk: dict, llm_response: str, streaming_msg: Any) -> list[tuple]:
    """What the stream loop yields for a line that reports an error; empty for any other line.

    The marker, then the live reply marked incomplete, or, with no text yet, the error a failed request shows.
    """
    error = ollama_error_of(chunk)
    if not error:
        return []
    logger.error("The model's stream reported an error: %s", error)
    meta = {"completed_type": INCOMPLETE_FINISH_REASON, "internal": True}
    marker = WorkflowMessage(type=_MARKER_TYPE, content="", metadata=meta)
    if llm_response.strip():
        streaming_msg.merge_metadata({"finish_reason": INCOMPLETE_FINISH_REASON})
        shown = streaming_msg.to_workflow_message()
    else:
        shown = WorkflowMessage(type="error", content=user_error_text(str(error)), metadata={"error": True})
    return [(marker, llm_response, False, False), (shown, llm_response, False, False)]


def stopped_pass(ctx: Any, llm_response: str | None, iteration: int) -> tuple | None:
    """``(llm_response, tool_calls, should_stop)`` for a pass whose stream failed, else None.

    No tool call of a failed answer runs and nothing is fed back; with no text the pass got no response at all.
    """
    if not stream_failed(ctx.workflow_messages, iteration):
        return None
    return (llm_response if (llm_response or "").strip() else None, [], True)


def stamp_reply_flags(entry: dict | None, iter_messages: Iterable[WorkflowMessage]) -> None:
    """Give the iteration's reply *entry* what its stream recorded: lightweight (#23204), incomplete (#24603)."""
    iter_messages = list(iter_messages)
    stamp_lightweight(entry, iter_messages)
    if entry is not None and entry.get("sender") == "assistant" and any(map(_is_failure, iter_messages)):
        entry["metadata"] = {**(entry.get("metadata") or {}), "finish_reason": INCOMPLETE_FINISH_REASON}


def incomplete_interpretation(chunk: dict) -> WorkflowMessage:
    """The closing chunk of a command interpretation whose stream reported an error after some text."""
    logger.warning("The interpretation stream reported an error: %s", ollama_error_of(chunk))
    meta = {"message_type": "command_interpretation", "streaming": True, "finish_reason": INCOMPLETE_FINISH_REASON}
    return WorkflowMessage(type="stream", content="", metadata=meta)
