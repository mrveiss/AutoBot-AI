# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
What ``ConversationHandlerMixin._persist_conversation`` does with a second reply to the same
user message (Issue #177): the terminal service and the chat flow both persist it.
"""

from unittest.mock import AsyncMock

import pytest

from chat_workflow.conversation import ConversationHandlerMixin
from chat_workflow.models import WorkflowSession

MESSAGE = "run ls command"
FIRST = "I'll run the ls command for you."
SECOND = "The command completed. Here are the results:\nfile1.txt\nfile2.txt"


@pytest.fixture
def persist(monkeypatch):
    """Persist replies into one session; the summary refresh and the cache write are stand-ins."""
    monkeypatch.setattr("chat_workflow.conversation.schedule_refresh", lambda *_args: None)
    handler = ConversationHandlerMixin()
    handler._save_conversation_history = AsyncMock()

    async def run(history: list, *turns: tuple) -> list:
        session = WorkflowSession(session_id="s-177", workflow=None, conversation_history=history)
        for message, reply in turns:
            await handler._persist_conversation("s-177", session, message, reply)
        handler._save_conversation_history.assert_awaited_with("s-177", session.conversation_history)
        return session.conversation_history

    return run


def _turn(user: str, assistant: str) -> dict:
    return {"user": user, "assistant": assistant}


@pytest.mark.asyncio
async def test_empty_history_creates_new_entry(persist):
    assert await persist([], (MESSAGE, FIRST)) == [_turn(MESSAGE, FIRST)]


@pytest.mark.asyncio
async def test_different_user_message_creates_new_entry(persist):
    earlier = _turn("previous question", "previous answer")
    assert await persist([earlier], (MESSAGE, FIRST)) == [earlier, _turn(MESSAGE, FIRST)]


@pytest.mark.asyncio
async def test_same_user_message_appends_response(persist):
    """The Issue #177 flow: the terminal interpretation first, then the chat reply."""
    assert await persist([], (MESSAGE, FIRST), (MESSAGE, SECOND)) == [_turn(MESSAGE, f"{FIRST}\n\n{SECOND}")]


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [FIRST, f"{FIRST}\n\n{SECOND}"])
async def test_response_already_in_the_entry_is_not_added_again(persist, stored):
    assert await persist([_turn(MESSAGE, stored)], (MESSAGE, FIRST)) == [_turn(MESSAGE, stored)]


@pytest.mark.asyncio
async def test_the_placeholder_is_filled_without_a_separator(persist):
    """Issue #715 registers the message with an empty reply before the model answers."""
    assert await persist([_turn(MESSAGE, "")], (MESSAGE, FIRST)) == [_turn(MESSAGE, FIRST)]


@pytest.mark.asyncio
async def test_the_history_keeps_the_ten_newest_turns(persist):
    older = [_turn(f"q{i}", f"a{i}") for i in range(10)]
    assert await persist(list(older), (MESSAGE, FIRST)) == [*older[1:], _turn(MESSAGE, FIRST)]
