# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``POST /chat/summarize`` reads the caller's own stored messages (#23911).

The route, the history manager's lookup and the summariser are real; the store, the ownership verdict and the model
are scripted.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import chat as chat_api
from testkit.stored_chat_fakes import history_over, request_for, stored_message

pytestmark = pytest.mark.asyncio

_OWNERS = {"alices-chat": "alice"}


def _gateway() -> SimpleNamespace:
    reply = SimpleNamespace(content="SUMMARY", error=None, usage=None)
    return SimpleNamespace(chat=AsyncMock(return_value=reply))


def _history():
    """A store of three messages; a read that names no limit would get only the newest one."""
    return history_over(
        stored_message("a", "the oldest words"),
        stored_message("b", "the middle words", "assistant"),
        {**stored_message("front-c", "the newest words"), "message_id": "c"},  # as the client's save stores one
    )


async def _summarize(history, message_ids, gateway, user="alice"):
    async def ownership(session_id, request):
        if _OWNERS.get(session_id) != user:
            raise HTTPException(status_code=403, detail="not your session")
        return {"authorized": True}

    body = SimpleNamespace(session_id="alices-chat", message_ids=message_ids, target_length=None)
    config = SimpleNamespace(get_selected_model=lambda: "m")
    with (
        patch("services.llm_service.get_llm_service", return_value=gateway),
        patch.object(chat_api, "validate_session_ownership", ownership),
        patch.object(chat_api, "provide_config_manager", return_value=config),
    ):
        fn = getattr(chat_api.summarize_conversation, "__wrapped__", chat_api.summarize_conversation)
        return await fn(body, request_for(history), {"username": user})


def _sent(gateway) -> str:
    return str(gateway.chat.await_args)


@pytest.mark.parametrize(
    ("asked", "included", "left_out"),
    [
        pytest.param(["a", "b"], ["the oldest words", "the middle words"], "the newest words", id="oldest-by-id"),
        pytest.param(["c"], ["the newest words"], "the oldest words", id="by-the-client-s-message-id"),
    ],
)
async def test_the_caller_s_own_conversation_is_summarised(asked, included, left_out):
    gateway = _gateway()

    response = await _summarize(_history(), asked, gateway)

    assert response.data["summary"] == "SUMMARY"
    assert response.data["original_message_count"] == len(included)
    assert all(text in _sent(gateway) for text in included)
    assert left_out not in _sent(gateway)


async def test_another_user_is_refused_before_anything_is_read():
    history, gateway = _history(), _gateway()

    with pytest.raises(HTTPException) as refused:
        await _summarize(history, ["a"], gateway, user="mallory")

    assert refused.value.status_code == 403
    history.load_session.assert_not_awaited()
    gateway.chat.assert_not_awaited()


async def test_unknown_identifiers_are_not_found():
    gateway = _gateway()

    with pytest.raises(HTTPException) as missing:
        await _summarize(_history(), ["nope"], gateway)

    assert missing.value.status_code == 404
    gateway.chat.assert_not_awaited()
