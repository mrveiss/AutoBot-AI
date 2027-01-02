# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the ``/v1`` compatible streams end an answer the model broke off (#24603).

Each protocol gets its own error event with one fixed sentence; the exception text goes to the log only.
"""

from __future__ import annotations

import json
from typing import AsyncIterator, List

from autobot_shared.logging_manager import get_logger
from llm_shared.models import INCOMPLETE_FINISH_REASON, UNKNOWN_FINISH_REASON

logger = get_logger(__name__)

BROKEN_ANSWER_MESSAGE = "The model stopped with an error; the answer is incomplete."

OPENAI_ERROR_LINE = f"data: {json.dumps({'error': {'message': BROKEN_ANSWER_MESSAGE, 'type': 'api_error'}})}\n\n"
_ANTHROPIC_ERROR = {"type": "error", "error": {"type": "api_error", "message": BROKEN_ANSWER_MESSAGE}}
ANTHROPIC_ERROR_EVENT = f"event: error\ndata: {json.dumps(_ANTHROPIC_ERROR)}\n\n"

#: Finish reasons of ours that the OpenAI schema does not have.
_OPENAI_FINISH_REASONS = {INCOMPLETE_FINISH_REASON: "length", UNKNOWN_FINISH_REASON: "stop"}


def openai_finish_reason(finish_reason: str | None) -> str:
    """*finish_reason* as an OpenAI client understands it."""
    return _OPENAI_FINISH_REASONS.get(finish_reason or "", finish_reason or "stop")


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
