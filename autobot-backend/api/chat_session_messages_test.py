# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``fetch_session_messages`` called directly: the page, the refusals, the open stall question (#21353)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.chat_session_messages import fetch_session_messages
from chat_workflow import stall_pending
from exceptions import InternalError, ResourceNotFoundError


def _manager(**read):
    return SimpleNamespace(get_session_messages=AsyncMock(**read))


def _request(workflow_manager=None):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(chat_workflow_manager=workflow_manager)))


@pytest.mark.asyncio
async def test_an_existing_session_returns_the_asked_page():
    manager = _manager(return_value=[{"content": "m"}])

    messages = await fetch_session_messages(_request(), manager, "s1", 20, 40)

    assert messages == [{"content": "m"}]
    manager.get_session_messages.assert_awaited_once_with("s1", limit=20, offset=40)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "read,raised",
    [
        ({"return_value": None}, ResourceNotFoundError),
        ({"side_effect": FileNotFoundError()}, ResourceNotFoundError),
        ({"side_effect": PermissionError()}, InternalError),
        ({"side_effect": ValueError("bad json")}, InternalError),
    ],
)
async def test_a_session_that_cannot_be_read_raises_the_mapped_error(read, raised):
    with pytest.raises(raised):
        await fetch_session_messages(_request(), _manager(**read), "s1", 20)


@pytest.mark.asyncio
async def test_an_open_stall_question_is_attached_to_the_newest_page(monkeypatch):
    question = {"type": stall_pending.QUESTION_TYPE, "question_id": "q1", "question": "Which one?"}
    pause = stall_pending.Pause([question], ())
    monkeypatch.setattr(stall_pending, "read_pause", AsyncMock(return_value=pause))
    stored = [{"content": "m"}]

    messages = await fetch_session_messages(_request(object()), _manager(return_value=stored), "s1", 20)

    assert messages[:1] == stored
    assert (messages[1]["id"], messages[1]["text"]) == ("stall-q1", "Which one?")
