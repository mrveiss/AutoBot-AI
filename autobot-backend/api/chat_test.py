# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the research-quarantine filter fix at api/chat.py call sites (#13009).

Two general-purpose chat surfaces in this module read the KB directly to
build response context/citations: ``process_chat_message`` (#10548 RAG
grounding, the primary ``/chat`` and ``/chat/message`` endpoints) and
``_enhance_with_knowledge_base`` (the AI-Stack chat pipeline). Both must
exclude quarantined research facts (#12622) the same way
``async_chat_workflow.py::_execute_kb_search`` already does.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

import api.chat as chat
from api.chat import _enhance_with_knowledge_base, process_chat_message
from api.schemas_chat import ChatMessage
from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER


@pytest.mark.asyncio
async def test_enhance_with_knowledge_base_applies_quarantine_filter():
    mock_kb = AsyncMock()
    mock_kb.search.return_value = [{"content": "fact"}]
    message = ChatMessage(content="what is autobot", session_id="s1", use_knowledge_base=True)

    await _enhance_with_knowledge_base(message, mock_kb)

    mock_kb.search.assert_called_once_with(query="what is autobot", top_k=10, filters=RESEARCH_QUARANTINE_FILTER)


@pytest.mark.asyncio
async def test_process_chat_message_citations_apply_quarantine_filter():
    """#10548: this is the live RAG-grounding path on every /chat turn."""
    mock_kb = AsyncMock()
    mock_kb.search.return_value = []

    message = ChatMessage(content="what is autobot", session_id="s1", use_knowledge_base=True)

    with (
        patch("api.chat._validate_session_id"),
        patch("api.chat._validate_and_pin_provider"),
        patch("api.chat._store_and_log_user_message", new=AsyncMock()),
        patch("api.chat._get_chat_context", new=AsyncMock(return_value=[])),
        patch("api.chat._build_llm_context", return_value=[]),
        patch("api.chat._resolve_chat_reasoning_effort", new=AsyncMock(return_value="auto")),
        patch(
            "api.chat._generate_ai_response",
            new=AsyncMock(return_value=({"content": "hi", "metadata": {}}, None)),
        ),
        patch("api.chat._store_and_log_ai_response", new=AsyncMock(return_value="msg-1")),
        patch(
            "api.chat.handle_message_completion",
            new=AsyncMock(return_value={"summary_created": False, "warning_triggered": False}),
        ),
    ):
        await process_chat_message(
            message=message,
            chat_history_manager=AsyncMock(get_session=AsyncMock(return_value={})),
            llm_service=AsyncMock(),
            memory_interface=AsyncMock(),
            knowledge_base=mock_kb,
            config={},
            request_id="req-1",
        )

    mock_kb.search.assert_called_once_with(query="what is autobot", top_k=10, filters=RESEARCH_QUARANTINE_FILTER)


# A bad role or approval category: the 400 names the valid choices (#17601).
_SESSION_ID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"


@pytest.fixture
def _owned(monkeypatch):
    monkeypatch.setattr(chat, "validate_chat_ownership", AsyncMock(return_value={"valid": True}))


@pytest.mark.asyncio
async def test_unknown_approval_category_400_names_the_valid_categories(_owned):
    with pytest.raises(HTTPException) as caught:
        await chat.set_session_approval_categories(
            _SESSION_ID, categories=["no_such_category"], current_user={}, request=None
        )
    assert caught.value.status_code == 400
    assert "no_such_category" in caught.value.detail
    assert "valid:" in caught.value.detail


@pytest.mark.asyncio
async def test_unknown_role_400_names_the_valid_roles(_owned):
    with pytest.raises(HTTPException) as caught:
        await chat.set_session_role(_SESSION_ID, role="no_such_role", current_user={}, request=None)
    assert caught.value.status_code == 400
    assert "no_such_role" in caught.value.detail
    assert "valid:" in caught.value.detail


class _Cfg:
    def get_selected_model(self):
        return "configured-local-model"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "requested, answered, expected",
    [
        ("requested-model", "answering-model", "requested-model"),
        (None, "answering-model", "answering-model"),
        (None, "", "configured-local-model"),
    ],
)
async def test_overflow_model_is_requested_then_answering_then_configured_never_a_literal(
    requested, answered, expected
):
    """#19760: the overflow limit is computed for a model in use, never a hard-coded vendor name."""
    response = type("R", (), {"model": answered})()
    with (
        patch.object(chat, "provide_config_manager", return_value=_Cfg()),
        patch.object(chat, "handle_message_completion", new=AsyncMock(return_value={})) as handle,
    ):
        await chat._apply_context_overflow(AsyncMock(), "s1", requested, response, [])

    assert handle.await_args.kwargs["model_name"] == expected


# ---------------------------------------------------------------------------
# Stored reply metadata: model and token usage on /chat and /chat/stream (#22123)
# ---------------------------------------------------------------------------


def _llm_reply(usage: dict):
    from types import SimpleNamespace

    return SimpleNamespace(content="the answer", error=None, model="llama-test", usage=usage)


async def _stored_metadata_via(entry, usage: dict) -> dict:
    """Run *entry* (``/chat`` or ``/chat/stream`` machinery) and return the metadata the reply was stored with."""
    manager = AsyncMock(get_session=AsyncMock(return_value={}))  # #20922: process_chat_message reads its thinking prefs
    llm = AsyncMock()
    llm.chat = AsyncMock(return_value=_llm_reply(usage))

    def _stream(messages, **kwargs):  # LLMService.stream yields text only; the sink carries model and usage (#23416)
        async def _chunks():
            yield "the "
            yield "answer"
            kwargs["usage_sink"].update({"model": "llama-test", **(usage or {})})

        return _chunks()

    llm.stream = _stream
    message = ChatMessage(content="hi", session_id="s1")
    stored = []

    async def _capture(ai_response, *_args):
        stored.append(ai_response)
        return "msg-1"

    with (
        patch("api.chat._validate_session_id"),
        patch("api.chat._validate_and_pin_provider"),
        patch("api.chat._store_and_log_user_message", new=AsyncMock()),
        patch("api.chat._get_chat_context", new=AsyncMock(return_value=[])),
        patch("api.chat._build_llm_context", return_value=[]),
        patch("api.chat._resolve_chat_reasoning_effort", new=AsyncMock(return_value="auto")),
        patch("api.chat._store_and_log_ai_response", new=_capture),
        patch("api.chat.retrieve_citations", new=AsyncMock(return_value=[])),
        patch(
            "api.chat.handle_message_completion",
            new=AsyncMock(return_value={"summary_created": False, "warning_triggered": False}),
        ),
    ):
        await entry(message, manager, llm)
    return stored[0]["metadata"]


async def _via_chat(message, manager, llm):
    await process_chat_message(message, manager, llm, AsyncMock(), AsyncMock(), {}, "req-1")


async def _via_chat_stream(message, manager, llm):
    stream = await chat.stream_chat_response(message, manager, llm, "req-1")
    async for _ in stream.body_iterator:
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [_via_chat, _via_chat_stream], ids=["chat", "chat_stream"])
async def test_stored_reply_carries_model_and_usage_on_every_route(entry):
    usage = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    metadata = await _stored_metadata_via(entry, usage)
    assert metadata["model"] == "llama-test"
    assert metadata["message_type"] == "llm_response"
    assert metadata["usage"] == usage


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [_via_chat, _via_chat_stream], ids=["chat", "chat_stream"])
async def test_stored_reply_has_no_usage_key_when_the_provider_reports_none(entry):
    metadata = await _stored_metadata_via(entry, {})
    assert metadata["model"] == "llama-test"
    assert "usage" not in metadata
    assert "usage" not in await _stored_metadata_via(entry, None)


# ---------------------------------------------------------------------------
# AI-stack route stores model and usage too (#22123)
# ---------------------------------------------------------------------------


async def _ai_stack_reply(ai_stack_response: dict) -> dict:
    client = AsyncMock()
    client.chat_message = AsyncMock(return_value=ai_stack_response)
    message = ChatMessage(content="hi", session_id="s1")
    with (
        patch("api.chat.get_ai_stack_client", new=AsyncMock(return_value=client)),
        patch("api.chat._get_ai_stack_message_limit", return_value=10),
    ):
        return await chat._generate_ai_stack_chat_response(message, [], None, AsyncMock(), None)


@pytest.mark.asyncio
async def test_ai_stack_reply_keeps_source_and_stores_reported_model_and_usage():
    usage = {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}
    reply = await _ai_stack_reply({"response": "ok", "agent": "chat", "model": "stack-model", "usage": usage})
    metadata = reply["metadata"]
    assert metadata["source"] == "ai_stack"
    assert metadata["model"] == "stack-model"
    assert metadata["message_type"] == "llm_response"
    assert metadata["usage"] == usage


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", [{}, {"usage": None}, {"usage": {}}], ids=["absent", "none", "empty"])
async def test_ai_stack_reply_has_no_usage_key_when_none_is_reported(reported):
    metadata = (await _ai_stack_reply({"response": "ok", **reported}))["metadata"]
    assert metadata["source"] == "ai_stack"
    assert metadata["model"] == "unknown"
    assert "usage" not in metadata
