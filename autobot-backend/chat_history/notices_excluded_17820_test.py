# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stored notice is a record of a turn: no model reads it, and an export still shows every row (#17820)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.chat_knowledge_manager import ChatKnowledgeManager
from chat_history.context_overflow import ConversationSummarizer
from chat_history.file_io import FileIOMixin
from chat_history.message_schema import ATTACHMENT_NOTICE_TYPE, CONTENT_NOTICE_TYPE, RECORD_MESSAGE_TYPES

pytestmark = pytest.mark.asyncio

_SPOKEN = {"sender": "user", "messageType": "message", "text": "how do I rotate the deploy key"}
_NOTICE_TEXT = "held back zebra"


def _record(message_type: str) -> dict:
    return {"sender": "system", "messageType": message_type, "text": _NOTICE_TEXT}


class _RecordingLLM:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def chat(self, messages, **_kwargs) -> SimpleNamespace:
        self.prompts.append(messages[0]["content"])
        return SimpleNamespace(content="a summary")


@pytest.mark.parametrize("kind", sorted(RECORD_MESSAGE_TYPES))
async def test_the_summariser_reads_what_was_said_and_no_record(kind) -> None:
    llm = _RecordingLLM()

    await ConversationSummarizer(gateway=llm).summarize_messages([_SPOKEN, _record(kind)], None)

    [prompt] = llm.prompts
    assert _SPOKEN["text"] in prompt and _NOTICE_TEXT not in prompt


@pytest.mark.parametrize("kind", [CONTENT_NOTICE_TYPE, ATTACHMENT_NOTICE_TYPE])
async def test_a_compiled_chat_leaves_the_notice_out(kind) -> None:
    llm = _RecordingLLM()
    manager = object.__new__(ChatKnowledgeManager)
    manager.llm_interface = llm
    spoken = {"sender": "user", "content": _SPOKEN["text"]}
    history = {"messages": [spoken, {**_record(kind), "content": _NOTICE_TEXT}]}
    manager.chat_history_manager = SimpleNamespace(get_chat_history=lambda _chat_id: history)
    manager.chat_contexts, manager.file_associations = {}, {}
    manager.knowledge_base = SimpleNamespace(add_content=AsyncMock(return_value="kb-1"))

    await manager.compile_chat_to_knowledge("chat-17820")

    [prompt] = llm.prompts
    assert _SPOKEN["text"] in prompt and _NOTICE_TEXT not in prompt


@pytest.mark.parametrize("export_format", ["txt", "md"])
async def test_an_export_shows_rows_of_either_shape(export_format) -> None:
    rows = [_SPOKEN, {"sender": "assistant", "content": "saved by the page"}]
    history = SimpleNamespace(load_session=AsyncMock(return_value=rows))

    exported = await FileIOMixin.export_session(history, "s1", export_format)

    assert _SPOKEN["text"] in exported and "saved by the page" in exported
