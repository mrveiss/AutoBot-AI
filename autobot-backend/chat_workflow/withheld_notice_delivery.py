# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat turn's notices that content was held back: streamed at once, stored with the chat (#17820)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable

from async_chat_workflow import WorkflowMessage
from chat_history.message_schema import CONTENT_NOTICE_TYPE
from security.withheld_notices import withheld_listener, withheld_sentence


def _notice(source_kind: str, reason: str) -> WorkflowMessage:
    return WorkflowMessage(
        type=CONTENT_NOTICE_TYPE,
        content=withheld_sentence(source_kind, reason),
        metadata={"code": "content_withheld", "source_kind": source_kind, "reason": reason},
    )


@asynccontextmanager
async def delivering_withheld_notices(session_id: str, emit: Callable[[Any], None]) -> AsyncIterator[None]:
    """Within the block, each source kind and reason is told once: *emit* now, the chat history on leaving."""
    notices: dict[tuple[str, str], WorkflowMessage] = {}

    def take(source_kind: str, reason: str) -> None:
        if (source_kind, reason) not in notices:
            notices[source_kind, reason] = _notice(source_kind, reason)
            emit(notices[source_kind, reason])

    with withheld_listener(take):
        try:
            yield
        finally:
            if notices:
                from chat_workflow.attachment_context import persist_notices

                await persist_notices(session_id, list(notices.values()))
