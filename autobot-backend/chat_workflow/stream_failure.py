# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An answer that breaks off ends the chat turn; the answer so far is kept, marked incomplete (#24603).

The chat workflow reads the model's stream itself. It ends early with an ``{"error": ...}`` line, or with a connection
that closes or drops before the final ``done`` line; ``lines_until_break`` turns the second into the first, so both are
handled in one place. The failed pass leaves an internal marker among the turn's messages: it stops the tool
continuation and marks the stored reply.
"""

from __future__ import annotations

import itertools
import json
import uuid
from types import SimpleNamespace
from typing import Any, AsyncIterable, AsyncIterator, Callable, Iterable

from async_chat_workflow import WorkflowMessage
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from chat_workflow.delta_stream import CONTENT_MODE_DELTA
from chat_workflow.stream_identity import stamp_lightweight
from chat_workflow.tool_call_args import visible_answer
from llm_shared.models import INCOMPLETE_FINISH_REASON
from services.llm_default_route import user_error_text
from utils.async_stream_processor import STREAM_BROKE_OFF, ollama_error_of

logger = get_logger(__name__)

_MARKER_TYPE = "segment_complete"  # internal stream control: kept for persistence, never stored as a message


def _carries_text(line: bytes) -> bool:
    """True when a stream line holds answer text."""
    try:
        chunk = json.loads(line)
    except ValueError:
        return False
    return isinstance(chunk, dict) and bool(chunk.get("response"))


async def lines_until_break(lines: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    """The stream's *lines*, then an error line when they end and the reader has not stopped at the final one.

    A connection that drops before any answer text raises as it is, so another model can still answer.
    """
    answered = False
    try:
        async for line in lines:
            answered = answered or _carries_text(line)
            yield line
    except Exception as exc:
        if not answered:
            raise
        logger.error("The model's stream broke off inside an answer: %s", describe_failure(exc))
    yield json.dumps({"error": STREAM_BROKE_OFF}).encode("utf-8")


def with_break_reported(response: Any) -> SimpleNamespace:
    """*response* for the stream loop, its content read through :func:`lines_until_break`."""
    return SimpleNamespace(content=lines_until_break(response.content))


def _is_failure(message: Any) -> bool:
    """True for the marker a failed pass leaves, as a message or as the graph's dict."""
    fields = message if isinstance(message, dict) else vars(message)
    completed = (fields.get("metadata") or {}).get("completed_type")
    return fields.get("type") == _MARKER_TYPE and completed == INCOMPLETE_FINISH_REASON


def turn_stream_failed(messages: Iterable[Any] | None) -> bool:
    """True when a model stream of this turn reported an error."""
    return any(map(_is_failure, messages or []))


def stream_failed(messages: Iterable[Any], iteration: int) -> bool:
    """True when the model's stream of *iteration* reported an error."""
    return any(_is_failure(m) and m.metadata.get("iteration") == iteration for m in messages)


def failed_stream_items(chunk: dict, llm_response: str, streaming_msg: Any) -> list[tuple]:
    """What the stream loop yields for a line that reports an error; empty for any other line.

    The marker, then the live reply marked incomplete, or, with no readable answer, the error a failed request shows.
    """
    error = ollama_error_of(chunk)
    if not error:
        return []
    logger.error("The model's stream reported an error: %s", error)
    meta = {"completed_type": INCOMPLETE_FINISH_REASON, "internal": True}
    marker = WorkflowMessage(type=_MARKER_TYPE, content="", metadata=meta)
    if visible_answer(llm_response):  # markup and reasoning alone are no answer
        streaming_msg.merge_metadata({"finish_reason": INCOMPLETE_FINISH_REASON})
        shown = streaming_msg.to_workflow_message()
    else:
        shown = WorkflowMessage(type="error", content=user_error_text(str(error)), metadata={"error": True})
    return [(marker, llm_response, False, False), (shown, llm_response, False, False)]


def stopped_pass(ctx: Any, llm_response: str | None, iteration: int) -> tuple | None:
    """``(llm_response, tool_calls, should_stop)`` for a pass whose stream failed, else None.

    No tool call of a failed answer runs and nothing is fed back; with no readable answer the pass got no response.
    """
    if not stream_failed(ctx.workflow_messages, iteration):
        return None
    return (llm_response if visible_answer(llm_response or "") else None, [], True)


def stamp_reply_flags(entry: dict | None, iter_messages: Iterable[WorkflowMessage]) -> None:
    """Give the iteration's reply *entry* what its stream recorded: lightweight (#23204), incomplete (#24603)."""
    iter_messages = list(iter_messages)
    stamp_lightweight(entry, iter_messages)
    if entry is not None and entry.get("sender") == "assistant" and any(map(_is_failure, iter_messages)):
        entry["metadata"] = {**(entry.get("metadata") or {}), "finish_reason": INCOMPLETE_FINISH_REASON}


def interpretation_frames() -> Callable[..., WorkflowMessage]:
    """The maker of one interpretation's frames: one message id, ``delta`` frames in ``seq`` order (#24603).

    So the client builds one reply from them, and the closing frame that marks it incomplete reaches that reply.
    """
    message_id, seq = str(uuid.uuid4()), itertools.count(1)

    def frame(content: str, **extra: Any) -> WorkflowMessage:
        meta = {"message_type": "command_interpretation", "streaming": True, "message_id": message_id}
        meta.update(content_mode=CONTENT_MODE_DELTA, seq=next(seq), **extra)
        return WorkflowMessage(type="stream", content=content, id=message_id, metadata=meta)

    return frame


def incomplete_interpretation(chunk: dict, shown: str, frame: Callable[..., WorkflowMessage]) -> list[WorkflowMessage]:
    """Log an interpretation stream's error; after some text, also the closing chunk that marks it incomplete."""
    logger.warning("The interpretation stream reported an error: %s", ollama_error_of(chunk))
    if not shown:
        return []
    return [frame("", finish_reason=INCOMPLETE_FINISH_REASON)]
