# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No summary reads a stored notice; it still reads command output, and an export shows every row (#17820)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.chat_knowledge_manager import ChatKnowledgeManager
from chat_history.context_overflow import ConversationSummarizer
from chat_history.file_io import FileIOMixin
from chat_history.message_schema import NOTICE_MESSAGE_TYPES
from type_defs.common import MessageTypes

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


@pytest.mark.parametrize("kind", sorted(NOTICE_MESSAGE_TYPES))
async def test_the_summariser_reads_what_was_said_and_no_notice(kind) -> None:
    llm = _RecordingLLM()

    await ConversationSummarizer(gateway=llm).summarize_messages([_SPOKEN, _record(kind)], None)

    [prompt] = llm.prompts
    assert _SPOKEN["text"] in prompt and _NOTICE_TEXT not in prompt


async def test_contrast_the_summariser_still_reads_command_output() -> None:
    llm = _RecordingLLM()
    output = {"sender": "system", "messageType": MessageTypes.TERMINAL_OUTPUT.value, "text": "disk is 91% full"}

    await ConversationSummarizer(gateway=llm).summarize_messages([_SPOKEN, output], None)

    [prompt] = llm.prompts
    assert "disk is 91% full" in prompt


@pytest.mark.parametrize("kind", sorted(NOTICE_MESSAGE_TYPES))
async def test_a_compiled_chat_leaves_the_notice_out(kind) -> None:
    llm = _RecordingLLM()
    manager = object.__new__(ChatKnowledgeManager)
    manager.llm_interface = llm
    spoken = {"sender": "user", "content": _SPOKEN["text"]}
    history = {"messages": [spoken, {**_record(kind), "content": _NOTICE_TEXT}]}
    manager.chat_history_manager = SimpleNamespace(get_chat_history=lambda _chat_id: history)
    manager.chat_contexts, manager.file_associations = {}, {}
    store_fact = AsyncMock(return_value={"status": "success", "fact_id": "kb-1"})
    manager.knowledge_base = SimpleNamespace(store_fact=store_fact)

    compiled = await manager.compile_chat_to_knowledge("chat-17820")

    [prompt] = llm.prompts
    assert _SPOKEN["text"] in prompt and _NOTICE_TEXT not in prompt
    stored = store_fact.await_args.kwargs
    assert compiled["kb_id"] == "kb-1" and stored["content"] == "a summary"
    assert stored["metadata"]["message_stats"]["total"] == 1  # the notice is not counted either
    assert _NOTICE_TEXT not in str(stored)


@pytest.mark.parametrize("export_format", ["txt", "md"])
async def test_an_export_shows_rows_of_either_shape(export_format) -> None:
    rows = [_SPOKEN, {"sender": "assistant", "content": "saved by the page"}]
    history = SimpleNamespace(load_session=AsyncMock(return_value=rows))

    exported = await FileIOMixin.export_session(history, "s1", export_format)

    assert _SPOKEN["text"] in exported and "saved by the page" in exported
