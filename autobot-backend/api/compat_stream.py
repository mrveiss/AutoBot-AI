# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the ``/v1`` compatible streams end an answer the model broke off (#24603).

Each protocol gets its own error event with one fixed sentence; the exception text goes to the log only.
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator, Awaitable, Dict, List

from api.schemas_code import ChatCompletionChunk, OAIDeltaMessage, OAIStreamChoice
from autobot_shared.logging_manager import get_logger
from llm_shared.models import INCOMPLETE_FINISH_REASON, UNKNOWN_FINISH_REASON

logger = get_logger(__name__)

BROKEN_ANSWER_MESSAGE = "The model stopped with an error; the answer is incomplete."

OPENAI_ERROR_LINE = f"data: {json.dumps({'error': {'message': BROKEN_ANSWER_MESSAGE, 'type': 'api_error'}})}\n\n"
_ANTHROPIC_ERROR = {"type": "error", "error": {"type": "api_error", "message": BROKEN_ANSWER_MESSAGE}}
ANTHROPIC_ERROR_EVENT = f"event: error\ndata: {json.dumps(_ANTHROPIC_ERROR)}\n\n"

#: Finish reasons of ours that the OpenAI schema does not have.
_OPENAI_FINISH_REASONS = {INCOMPLETE_FINISH_REASON: "length", UNKNOWN_FINISH_REASON: "stop"}


def failed_usage_fields(failures: List[Exception]) -> Dict[str, Any]:
    """What the usage record of a streamed answer also says when the model broke it off; else nothing (#24603)."""
    return {"success": False, "error_message": BROKEN_ANSWER_MESSAGE} if failures else {}


def openai_finish_reason(finish_reason: str | None) -> str:
    """*finish_reason* as an OpenAI client understands it."""
    return _OPENAI_FINISH_REASONS.get(finish_reason or "", finish_reason or "stop")


def streamed_finish_reason(request: Any) -> str | None:
    """Why a streamed answer ended, as its provider reported it on *request*'s ``usage_sink``; None when it did not."""
    return (getattr(request, "usage_sink", None) or {}).get("done_reason")


async def text_until_failure(chunks: AsyncIterator[str], failures: List[Exception]) -> AsyncIterator[str]:
    """The non-empty text of *chunks*; a model failure ends it and is put in *failures*.

    A client that goes away (``GeneratorExit``, ``CancelledError``) is not a failure and passes through.
    """
    try:
        async for chunk in chunks:
            if chunk:
                yield chunk
    except Exception as exc:
        logger.error("The model's stream failed: %s", exc, exc_info=True)
        failures.append(exc)


def delta_chunk_sse(
    completion_id: str, created: int, model_name: str, delta: OAIDeltaMessage, finish_reason: str | None
) -> str:
    """Render one delta chunk as an SSE line (helper for _stream_generator)."""
    chunk = ChatCompletionChunk(
        id=completion_id,
        created=created,
        model=model_name,
        choices=[OAIStreamChoice(index=0, delta=delta, finish_reason=finish_reason)],
    )
    return f"data: {chunk.model_dump_json()}\n\n"


async def record_quietly(recording: Awaitable[None]) -> None:
    """Await the spend recording of a broken answer; its own failure must not keep the error event back."""
    try:
        await recording
    except Exception as exc:
        logger.error("Recording the usage of a broken answer failed: %s", exc, exc_info=True)
