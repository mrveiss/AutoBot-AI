# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``fetch_session_messages`` on its own: the stored page, its errors, and the pending stall card (#21353)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest

from api.chat_session_messages import fetch_session_messages
from autobot_shared.error_boundaries.types import ErrorCategory
from chat_history import ChatHistoryManager
from chat_workflow import stall_pending
from exceptions import InternalError, ResourceNotFoundError

pytestmark = pytest.mark.asyncio

STORED = [{"id": "m1", "type": "response", "text": "hello"}]
QUESTION = {"type": stall_pending.QUESTION_TYPE, "question_id": "q1", "question": "Go on?"}


def _request():
    """A request on an app whose chat workflow is up, which is what the card lookup needs."""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(chat_workflow_manager=object())))


def _history(**behaviour):
    manager = create_autospec(ChatHistoryManager, instance=True)
    manager.get_session_messages.configure_mock(**behaviour)  # autospec keeps the real signature
    return manager


def _pause(monkeypatch, *interrupts):
    pause = stall_pending.Pause(list(interrupts), ())
    monkeypatch.setattr(stall_pending, "read_pause", AsyncMock(return_value=pause))


async def test_the_stored_messages_of_a_session_are_returned(monkeypatch):
    _pause(monkeypatch)
    history = _history(return_value=list(STORED))

    assert await fetch_session_messages(_request(), history, "s1", 20, 0) == STORED
    history.get_session_messages.assert_awaited_once_with("s1", limit=20, offset=0)


async def test_an_open_stall_question_is_attached_after_the_stored_messages(monkeypatch):
    _pause(monkeypatch, QUESTION)

    messages = await fetch_session_messages(_request(), _history(return_value=list(STORED)), "s1", 20)

    assert messages[:-1] == STORED
    assert (messages[-1]["id"], messages[-1]["type"], messages[-1]["text"]) == (
        "stall-q1",
        stall_pending.QUESTION_TYPE,
        "Go on?",
    )


@pytest.mark.parametrize(
    ("behaviour", "error", "status"),
    [
        ({"return_value": None}, ResourceNotFoundError, 404),
        ({"side_effect": FileNotFoundError()}, ResourceNotFoundError, 404),
        ({"side_effect": PermissionError()}, InternalError, 500),
        ({"side_effect": ValueError("bad json")}, InternalError, 500),
    ],
    ids=["no-session", "no-file", "no-access", "corrupted"],
)
async def test_a_session_that_cannot_be_read_raises_the_routes_error(behaviour, error, status):
    with pytest.raises(error) as caught:
        await fetch_session_messages(_request(), _history(**behaviour), "s1", 20)

    category: ErrorCategory = caught.value.error_category
    assert ErrorCategory.get_status_code_for_category(category) == status
