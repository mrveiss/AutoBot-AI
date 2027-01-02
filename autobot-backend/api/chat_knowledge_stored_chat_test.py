# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stored chat is compiled into the knowledge base from its own file (#23752).

The compile asked its history manager for a method that no class defines, and the tests gave it a fake that had one.
So the history manager here is the real one, over a folder of the test, and the rows are built by its own writer.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest
from fastapi import HTTPException

from api import chat_knowledge
from api.chat_knowledge_manager import ChatKnowledgeManager
from chat_history import ChatHistoryManager
from chat_history.message_schema import ATTACHMENT_NOTICE_TYPE, CONTENT_NOTICE_TYPE
from knowledge_base import KnowledgeBase
from type_defs.common import MessageTypes

CHAT = "stored-chat"
QUESTION, ANSWER = "how do I rotate the deploy key", "run the rotation task"
SYSTEM_LINE = "the session was resumed"

#: Rows that record what a turn did: (sender, text, kind).
RECORDS = [
    ("system", "attachment kept aside", ATTACHMENT_NOTICE_TYPE),
    ("system", "content held back", CONTENT_NOTICE_TYPE),
    ("system", "disk is 91% full", MessageTypes.TERMINAL_OUTPUT.value),
    ("assistant", "may I run this command", MessageTypes.COMMAND_APPROVAL_REQUEST.value),
]
ROWS = [("user", QUESTION, "default"), *RECORDS, ("system", SYSTEM_LINE, "default"), ("assistant", ANSWER, "response")]


class _RecordingLLM:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def chat(self, messages, **_kwargs) -> SimpleNamespace:
        self.prompts.append(messages[0]["content"])
        return SimpleNamespace(content="a summary")


@pytest.fixture
def manager(tmp_path, monkeypatch) -> ChatKnowledgeManager:
    """The real manager and history manager; the model and the knowledge base are scripted."""
    chats = tmp_path / "chats"
    chats.mkdir()
    history = ChatHistoryManager(history_file=str(tmp_path / "history.json"), use_redis=False)
    history.redis_client, history.encryption_enabled = None, False
    monkeypatch.setattr(history, "_get_chats_directory", lambda: str(chats))

    built = object.__new__(ChatKnowledgeManager)
    built.chat_history_manager, built.llm_interface = history, _RecordingLLM()
    built.chat_contexts, built.file_associations = {}, {}
    built.knowledge_base = create_autospec(KnowledgeBase, instance=True)
    built.knowledge_base.store_fact.return_value = {"status": "success", "fact_id": "kb-1"}
    monkeypatch.setattr(chat_knowledge, "get_chat_knowledge_manager_instance", AsyncMock(return_value=built))
    monkeypatch.setattr(chat_knowledge, "context_owner_id", AsyncMock(return_value="alice"))
    return built


def _store(manager: ChatKnowledgeManager, rows) -> None:
    history = manager.chat_history_manager
    messages = [history._build_message_dict(sender, text, kind, None, None) for sender, text, kind in rows]
    _write(manager, json.dumps({"chatId": CHAT, "name": "A chat", "messages": messages}))


def _write(manager: ChatKnowledgeManager, document: str) -> None:
    with open(f"{manager.chat_history_manager._get_chats_directory()}/{CHAT}_chat.json", "w", encoding="utf-8") as file:
        file.write(document)


async def _compile(**fields) -> dict:
    """The answer of the compile route to the owner of the chat."""
    body = SimpleNamespace(**{"chat_id": CHAT, "title": None, "include_system_messages": False, **fields})
    return (await chat_knowledge.compile_chat_to_knowledge(body, SimpleNamespace(), {}))["data"]["compiled"]


async def test_a_stored_chat_becomes_an_entry_of_what_was_said(manager) -> None:
    _store(manager, ROWS)

    compiled = await _compile(title="Key rotation")

    [prompt] = manager.llm_interface.prompts
    assert QUESTION in prompt and ANSWER in prompt
    assert [text for _, text, _ in RECORDS if text in prompt] == [] and SYSTEM_LINE not in prompt
    stored = manager.knowledge_base.store_fact.await_args.kwargs
    assert (compiled["kb_id"], stored["content"]) == ("kb-1", "a summary")
    assert stored["metadata"]["message_stats"] == {"total": 2, "user": 1, "assistant": 1}


async def test_the_entry_keeps_its_owner_its_title_and_its_chat(manager) -> None:
    _store(manager, ROWS)

    await _compile(title="Key rotation")

    metadata = manager.knowledge_base.store_fact.await_args.kwargs["metadata"]
    assert (metadata["owner_id"], metadata["visibility"]) == ("alice", "private")
    assert (metadata["title"], metadata["source"]) == ("Key rotation", f"chat_{CHAT}")


async def test_system_messages_are_read_when_asked_for_and_records_never(manager) -> None:
    _store(manager, ROWS)

    await _compile(include_system_messages=True)

    [prompt] = manager.llm_interface.prompts
    assert SYSTEM_LINE in prompt
    assert [text for _, text, _ in RECORDS if text in prompt] == []


@pytest.mark.parametrize("rows", [None, [], RECORDS], ids=["no-file", "no-messages", "only-records"])
async def test_a_chat_that_says_nothing_is_refused_with_a_reason(manager, rows) -> None:
    if rows is not None:
        _store(manager, rows)

    with pytest.raises(HTTPException) as refused:
        await _compile()

    assert refused.value.status_code == 422 and "no content to compile" in refused.value.detail
    assert manager.llm_interface.prompts == []
    manager.knowledge_base.store_fact.assert_not_awaited()


async def test_a_damaged_chat_is_a_failure_and_not_an_empty_chat(manager) -> None:
    _write(manager, "not json")

    with pytest.raises(HTTPException) as failed:
        await _compile()

    assert failed.value.status_code == 500
    manager.knowledge_base.store_fact.assert_not_awaited()
