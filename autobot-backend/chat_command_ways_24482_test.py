# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A slash command on every way in: run by the chat's workflow routes, refused plainly elsewhere (#24482).

Each way in is driven with a ``/secrets`` command and stand-ins that fail the test when a model, a planner or a
history write is reached. The workflow routes themselves are covered in ``slash_secrets_command_24470_test.py``.
"""

from __future__ import annotations

import contextlib
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import (
    ai_stack_integration,
    anthropic_compat,
)
from api import chat as chat_api
from api import (
    chat_compare,
    chat_embed,
    chat_streaming,
    openai_compat,
    overseer_handlers,
    telegram_bot,
    websockets,
    whatsapp,
)
from api.schemas_chat import ChatMessage, CompareRequest
from api.schemas_code import ChatCompletionRequest
from api.schemas_knowledge import ChatRequest
from chat_command_gate import COMMANDS_UNAVAILABLE, is_chat_command, is_known_command, masked_saved_messages
from chat_workflow.manager import ChatWorkflowManager
from services.conversation_export import _save_import
from services.gateway.adapters.telegram_adapter import TelegramAdapter
from slash_secrets_command import SecretsCommand, _AddSecret, secrets_command_args

_VALUE = "x" * 16
_TYPED = f"/secrets add db password {_VALUE}"
_ADMIN = {"username": "root", "user_id": "u-root", "role": "admin"}
_PATH_LINE = "/tmp is full"  # begins like a command and is none


class _Reached(Exception):
    """A stand-in for a model, a planner or a history write was reached."""


def _unreachable() -> AsyncMock:
    return AsyncMock(side_effect=_Reached)


@pytest.fixture
def no_turn(monkeypatch):
    """Neither of the two doors into a blocking chat turn may be opened."""
    for name in ("_prepare_turn", "_execute_ai_stack_chat_pipeline"):
        monkeypatch.setattr(chat_api, name, _unreachable())


def _message(content: str) -> ChatMessage:
    return ChatMessage(content=content, role="user", session_id="chat-1")


async def _read(response) -> str:
    return "".join([str(chunk) async for chunk in response.body_iterator])


@pytest.mark.parametrize("text", [_TYPED, "/secrets@autobot_bot list", "/secret show a", "/help", "  /status now"])
def test_a_command_is_recognised(text):
    assert is_chat_command(text) and is_known_command(text)


@pytest.mark.parametrize("text", ["add this to my secrets", "/etc/hosts is wrong", "see /help", None])
def test_an_ordinary_message_is_not_a_command(text):
    assert not is_chat_command(text) and not is_known_command(text)


@pytest.mark.parametrize("text", [_PATH_LINE, "/init the project"])
def test_an_unknown_word_is_a_command_to_the_workflow_routes_only(text):
    assert is_chat_command(text) and not is_known_command(text)


def test_a_command_addressed_to_a_bot_by_name_is_a_secrets_command():
    assert secrets_command_args("/secrets@autobot_bot add a token b") == "add a token b"


async def test_the_chat_routes_and_messengers_shared_turn_refuses_a_command(no_turn):
    history = MagicMock()

    reply = await chat_api.process_chat_message(_message(_TYPED), history, MagicMock(), None, None, {}, "r")

    assert reply.content == COMMANDS_UNAVAILABLE
    assert history.method_calls == []


async def test_the_shared_turn_still_takes_an_ordinary_message(no_turn):
    with pytest.raises(_Reached):
        await chat_api.process_chat_message(_message("hello"), MagicMock(), MagicMock(), None, None, {}, "r")


async def test_telegram_answers_that_commands_are_not_available(monkeypatch, no_turn):
    send = AsyncMock()
    monkeypatch.setattr(telegram_bot, "send_telegram_response", send)
    monkeypatch.setattr(telegram_bot, "chat_history_manager_for", lambda _state: MagicMock())
    update = {"message": {"message_id": 7, "text": f"/secrets@autobot_bot add a token {_VALUE}"}}
    update["message"].update({"chat": {"id": 5, "type": "group"}, "from": {"id": 9}})
    unified = await TelegramAdapter().normalize_message(update)
    app = SimpleNamespace(state=SimpleNamespace(llm_service=MagicMock(), memory_interface=None))

    await telegram_bot._route_to_chat_and_reply(app, unified)

    assert send.await_args.kwargs["response_text"] == COMMANDS_UNAVAILABLE


async def test_whatsapp_answers_that_commands_are_not_available(monkeypatch, no_turn):
    send = AsyncMock()
    monkeypatch.setattr(whatsapp, "send_whatsapp_response", send)
    monkeypatch.setattr("utils.chat_utils.get_chat_history_manager", lambda _request: MagicMock())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(llm_service=MagicMock())))
    unified = SimpleNamespace(channel_id="371", user_id="371", message=_TYPED, metadata={})

    await whatsapp._route_to_chat_and_reply(request, unified)

    send.assert_awaited_once_with("371", COMMANDS_UNAVAILABLE)


async def test_the_direct_stream_refuses_a_command(no_turn):
    response = await chat_streaming.stream_chat_response(_message(_TYPED), MagicMock(), MagicMock(), "r")

    sent = await _read(response)

    assert COMMANDS_UNAVAILABLE in sent and '"type": "end"' in sent
    assert _VALUE not in sent


async def test_the_ai_stack_routes_shared_turn_refuses_a_command(no_turn):
    reply = await chat_api.process_ai_stack_chat_message(_message(_TYPED), MagicMock(), None, {}, "r")

    assert reply.content == COMMANDS_UNAVAILABLE


@pytest.mark.parametrize("use_ai_stack", [True, False])
async def test_the_ai_stack_stream_says_so_too(monkeypatch, no_turn, use_ai_stack):
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: MagicMock())
    message = ChatMessage(content=_TYPED, role="user", session_id="chat-1", use_ai_stack=use_ai_stack)

    sent = "".join([event async for event in chat_api._generate_ai_stack_stream(message, MagicMock(), "r", None)])

    chunks = [json.loads(line[6:]) for line in sent.splitlines() if line.startswith("data: ")]
    assert "".join(chunk.get("content", "") for chunk in chunks) == COMMANDS_UNAVAILABLE


async def test_the_ai_stack_integration_chat_refuses_a_command(monkeypatch):
    monkeypatch.setattr(ai_stack_integration, "get_ai_stack_client", _unreachable())

    with pytest.raises(HTTPException) as refused:
        await ai_stack_integration.chat(
            ChatRequest(message=_TYPED), admin_check=True, knowledge_base=None, current_user=_ADMIN
        )

    assert (refused.value.status_code, refused.value.detail) == (400, COMMANDS_UNAVAILABLE)


@pytest.mark.parametrize("prompt, context", [(_TYPED, None), ("compare this", _TYPED)], ids=["prompt", "context"])
async def test_compare_asks_no_model(monkeypatch, prompt, context):
    monkeypatch.setattr(chat_compare, "_get_compare_interface", _unreachable())
    body = CompareRequest(prompt=prompt, context=context, models=["a/m", "b/m"])

    sent = await _read(await chat_compare.compare_models(body, MagicMock(), current_user=_ADMIN))

    assert sent.count(COMMANDS_UNAVAILABLE) == 2
    assert _VALUE not in sent


@pytest.mark.parametrize("accept", ["application/json", "text/event-stream"])
def test_the_embed_widget_is_told_and_no_model_is_asked(monkeypatch, accept):
    monkeypatch.setattr(chat_embed, "_check_embed_origin", lambda _request: None)
    monkeypatch.setattr(chat_embed._embed_rate_limiter, "acquire", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_embed, "_get_llm_service", _unreachable())
    app = FastAPI()
    app.include_router(chat_embed.router)

    response = TestClient(app).post("/chats/embed/message", json={"message": _TYPED}, headers={"accept": accept})

    assert response.status_code == 200
    assert COMMANDS_UNAVAILABLE in response.text and _VALUE not in response.text


def _turns(*contents):
    return [{"role": role, "content": content} for role, content in contents]


_NEWEST_IS_SECRET = [
    _turns(("user", _TYPED)),
    _turns(("user", "hi"), ("assistant", "hello"), ("user", _TYPED)),
]


def _api_call(api: str, turns: list):
    """One compatible-API request and the call that serves it."""
    if api == "openai":
        body = ChatCompletionRequest(messages=turns)
        return body, openai_compat, openai_compat._complete_chat(body, None)
    body = anthropic_compat.AnthropicRequest(model="m", max_tokens=8, messages=turns)
    return body, anthropic_compat, anthropic_compat._handle_messages(body, None)


def _no_model(monkeypatch) -> None:
    """The budget check is the first thing after the guard, so reaching it means the request went on."""
    for module in (openai_compat, anthropic_compat):
        monkeypatch.setattr(module, "enforce_chat_budget", _unreachable())


@pytest.mark.parametrize("turns", _NEWEST_IS_SECRET, ids=["alone", "newest"])
@pytest.mark.parametrize("api", ["openai", "anthropic"])
async def test_the_api_aliases_refuse_a_secrets_command(monkeypatch, turns, api):
    _no_model(monkeypatch)
    _body, _module, call = _api_call(api, turns)

    with pytest.raises(HTTPException) as refused:
        await call

    assert (refused.value.status_code, refused.value.detail) == (400, COMMANDS_UNAVAILABLE)


@pytest.mark.parametrize("text", [_PATH_LINE, "/init", "/status", "/help"])
@pytest.mark.parametrize("api", ["openai", "anthropic"])
async def test_the_api_aliases_leave_a_clients_own_command_alone(monkeypatch, text, api):
    _no_model(monkeypatch)
    body, _module, call = _api_call(api, _turns(("user", text)))

    with pytest.raises(_Reached):
        await call

    assert body.messages[0].content == text


def _blocks(*texts):
    return [{"type": "text", "text": text} for text in texts]


@pytest.mark.parametrize(
    "api, older",
    [
        ("openai", _TYPED),
        ("anthropic", _TYPED),
        ("anthropic", _blocks(_TYPED)),
        ("anthropic", _blocks("/secrets add db password ", _VALUE)),
        ("anthropic", _blocks("a note", _TYPED)),
    ],
    ids=["openai", "string", "block", "split", "after-a-note"],
)
async def test_a_conversation_goes_on_after_a_refused_command_without_the_value(monkeypatch, api, older):
    _no_model(monkeypatch)
    body, module, call = _api_call(api, _turns(("user", older), ("user", "and now?")))

    with pytest.raises(_Reached):
        await call

    sent = module._build_llm_request(body).messages
    assert _VALUE not in str(sent)
    assert "/secrets add" in str(sent) and sent[-1]["content"] == "and now?"


async def test_the_ai_stack_integration_chat_passes_no_value_on(monkeypatch):
    client = SimpleNamespace(chat_message=AsyncMock(return_value={}))
    monkeypatch.setattr(ai_stack_integration, "get_ai_stack_client", AsyncMock(return_value=client))
    request = ChatRequest(message=_PATH_LINE, context=_TYPED, chat_history=_turns(("user", _TYPED)))

    await ai_stack_integration.chat(request, admin_check=True, knowledge_base=None, current_user=_ADMIN)

    assert client.chat_message.await_args.kwargs["message"] == _PATH_LINE
    assert _VALUE not in str(client.chat_message.await_args.kwargs)


async def test_the_shared_turns_take_a_line_that_only_begins_like_a_command(no_turn):
    # the AI Stack turn words a failure inside it as a 500, so the pipeline's own call is what is asserted
    with pytest.raises(_Reached):
        await chat_api.process_chat_message(_message(_PATH_LINE), MagicMock(), MagicMock(), None, None, {}, "r")
    with pytest.raises(HTTPException):
        await chat_api.process_ai_stack_chat_message(_message(_PATH_LINE), MagicMock(), None, {}, "r")
    with pytest.raises(_Reached):
        await chat_streaming.stream_chat_response(_message(_PATH_LINE), MagicMock(), MagicMock(), "r")

    chat_api._execute_ai_stack_chat_pipeline.assert_awaited_once()


async def test_compare_takes_it(monkeypatch):
    interface = _unreachable()
    monkeypatch.setattr(chat_compare, "_get_compare_interface", interface)
    body = CompareRequest(prompt=_PATH_LINE, models=["a/m"])

    with contextlib.suppress(HTTPException, _Reached):  # the route words what fails inside it
        await chat_compare.compare_models(body, MagicMock(), current_user=_ADMIN)

    interface.assert_awaited_once()


def test_the_embed_widget_takes_it(monkeypatch):
    service = _unreachable()
    monkeypatch.setattr(chat_embed, "_check_embed_origin", lambda _request: None)
    monkeypatch.setattr(chat_embed._embed_rate_limiter, "acquire", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_embed, "_get_llm_service", service)
    app = FastAPI()
    app.include_router(chat_embed.router)

    TestClient(app, raise_server_exceptions=False).post("/chats/embed/message", json={"message": _PATH_LINE})

    service.assert_awaited_once()


async def test_the_overseer_and_the_event_socket_take_it(monkeypatch):
    monkeypatch.setattr(overseer_handlers, "_get_chat_history_manager", MagicMock)
    monkeypatch.setattr(overseer_handlers, "_require_session_owner", AsyncMock())
    planner = MagicMock(side_effect=_Reached)
    monkeypatch.setattr(overseer_handlers, "OverseerAgent", planner)
    socket = SimpleNamespace(send_json=AsyncMock())
    handler = overseer_handlers.OverseerWebSocketHandler(socket, "chat-1", "root")
    handler.handle_query = AsyncMock()

    await handler.handle_message({"type": "query", "query": _PATH_LINE})
    await handler._current_task
    await overseer_handlers.submit_query("chat-8", _PATH_LINE, MagicMock(), current_user=_ADMIN)
    await websockets._handle_websocket_message(
        socket, json.dumps({"type": "user_message", "content": _PATH_LINE}), "u-root", _ADMIN
    )

    handler.handle_query.assert_awaited_once()
    planner.assert_called_once_with("chat-8")
    socket.send_json.assert_not_awaited()


def test_a_resume_takes_it():
    assert chat_streaming.resume_decision({"approved": False, "reason": _PATH_LINE}, "chat-1")["reason"]


async def test_an_imported_conversation_keeps_no_value():
    history = SimpleNamespace(load_session=AsyncMock(return_value=[]), save_session=AsyncMock())

    await _save_import(history, {"messages": [_saved(_TYPED), _saved(_PATH_LINE)]}, "chat-1", False, "skip", None)

    saved = history.save_session.await_args.kwargs["messages"]
    assert [entry["content"] for entry in saved] == ["/secrets add **********", _PATH_LINE]


async def test_the_overseer_socket_starts_no_query(monkeypatch):
    monkeypatch.setattr(overseer_handlers, "_get_chat_history_manager", MagicMock)
    socket = SimpleNamespace(send_json=AsyncMock())
    handler = overseer_handlers.OverseerWebSocketHandler(socket, "chat-1", "root")

    await handler.handle_message({"type": "query", "query": _TYPED})

    assert socket.send_json.await_args.args[0]["error"] == COMMANDS_UNAVAILABLE
    assert handler._current_task is None


async def test_the_overseer_query_route_plans_nothing(monkeypatch):
    monkeypatch.setattr(overseer_handlers, "_require_session_owner", AsyncMock())
    monkeypatch.setattr(overseer_handlers, "OverseerAgent", MagicMock(side_effect=_Reached))

    answer = await overseer_handlers.submit_query("chat-9", _TYPED, MagicMock(), current_user=_ADMIN)

    assert answer == {"success": False, "error": COMMANDS_UNAVAILABLE}


async def test_the_event_socket_answers_a_command_and_logs_no_text(caplog):
    caplog.set_level(logging.DEBUG, logger=websockets.logger.name)
    socket = SimpleNamespace(send_json=AsyncMock())

    await websockets._handle_websocket_message(
        socket, json.dumps({"type": "user_message", "content": _TYPED}), "u-root", _ADMIN
    )
    await websockets._handle_websocket_message(socket, _TYPED, "u-root", _ADMIN)

    socket.send_json.assert_awaited_once_with({"type": "error", "payload": {"message": COMMANDS_UNAVAILABLE}})
    assert _VALUE not in caplog.text


@pytest.mark.parametrize("field", ["reason", "answer"])
def test_a_resume_takes_no_command(field):
    with pytest.raises(HTTPException) as refused:
        chat_streaming.resume_decision({"approved": False, field: _TYPED}, "chat-1")

    assert (refused.value.status_code, refused.value.detail) == (400, COMMANDS_UNAVAILABLE)


def _saved(content: str, sender: str = "user") -> dict:
    return {"sender": sender, "content": content, "timestamp": "2027-01-01T00:00:00Z"}


async def test_a_saved_copy_keeps_no_command_as_typed():
    history = SimpleNamespace(load_session=AsyncMock(return_value=[{"sender": "user", "text": "/secrets show kept"}]))
    messages = [_saved(_TYPED), _saved("/secrets show kept"), _saved("hello"), _saved("/secrets list", "assistant")]

    saved = await masked_saved_messages(history, "chat-1", messages)

    assert [entry["content"] for entry in saved] == [
        "/secrets add **********",
        "/secrets show kept",
        "hello",
        "/secrets list",
    ]


async def test_a_saved_copy_is_masked_when_the_history_cannot_be_read():
    history = SimpleNamespace(load_session=AsyncMock(side_effect=PermissionError))

    saved = await masked_saved_messages(history, "chat-1", [_saved(_TYPED)])

    assert saved[0]["content"] == "/secrets add **********"


async def test_the_save_route_stores_no_value(monkeypatch):
    history = SimpleNamespace(load_session=AsyncMock(return_value=[]), save_session=AsyncMock(return_value={}))
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: history)

    await chat_api.save_chat_by_id(
        "chat-1",
        current_user=_ADMIN,
        request_data={"data": {"messages": [_saved(_TYPED)]}},
        request=MagicMock(),
        ownership={},
    )

    assert _VALUE not in str(history.save_session.await_args.kwargs["messages"])


async def test_the_turns_answer_carries_the_text_the_history_holds(monkeypatch):
    monkeypatch.setattr(SecretsCommand, "execute", AsyncMock(return_value=MagicMock(content="done", file_paths=[])))
    monkeypatch.setattr("chat_history.ChatHistoryManager", lambda: SimpleNamespace(add_message=AsyncMock()))
    persist = AsyncMock()
    stand_in = SimpleNamespace(_persist_user_message=persist)

    replies = [reply async for reply in ChatWorkflowManager.process_message_stream(stand_in, "chat-1", _TYPED)]

    assert replies[0].metadata["user_message_text"] == persist.await_args.args[1] == "/secrets add **********"


async def test_the_hidden_form_of_a_value_is_not_stored_as_a_value(monkeypatch):
    monkeypatch.setattr("api.secrets.create_secret", _unreachable())

    result = await _AddSecret("db password **********", "chat-1", MagicMock()).run()

    assert result.success is False
