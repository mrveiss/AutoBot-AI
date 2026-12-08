# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.chat`` endpoints (#22754).

Replaces the ``inspect.getsource`` string assertions that ``TestBatch58ChatMigrations``,
``TestSendDirectChatResponseEndpoint`` and ``TestSendChatMessageByIdEndpoint`` made about
``list_chats``, ``process_chat_message`` (the work behind ``POST /chat``),
``send_chat_message_by_id`` and ``send_direct_chat_response``. The contract judged here is what
a caller sees: the success shape, the status and error envelope when a dependency raises
(``detail.error`` with a category and an operation, never the internal exception text), and the
SSE events of the two streaming endpoints.

Authentication and chat ownership are overridden so only the handlers are under test; the
ownership gate itself is covered by the session-ownership tests.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import chat_workflow
from api import chat

_LEAK = "internal-boom-detail"
_SID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"
_USER = {"username": "alice", "user_id": "u-1", "role": "user"}
_ORIGINAL_OWNERSHIP = chat.validate_chat_ownership  # the key the route's ``Depends`` was built with
_MESSAGE_URL = f"/api/chats/{_SID}/message"
_SEND_REQUESTS = [
    (_MESSAGE_URL, {"message": "hello"}),
    ("/api/chat/direct", {"message": "yes", "chat_id": _SID}),
]


class _Workflow:
    """Stands in for ``ChatWorkflowManager``: yields *items*, then raises *error*."""

    built = 0
    fail_initialize = False

    def __init__(self, items=(), error=None) -> None:
        type(self).built += 1
        self.items, self.error, self.calls = items, error, []

    async def initialize(self) -> None:
        if type(self).fail_initialize:
            raise RuntimeError(_LEAK)

    async def process_message_stream(self, **kwargs):
        self.calls.append(kwargs)
        for item in self.items:
            yield item
        if self.error:
            raise self.error


@pytest.fixture
def ownership(monkeypatch) -> AsyncMock:
    mock = AsyncMock(return_value={"valid": True})
    monkeypatch.setattr(chat, "validate_chat_ownership", mock)
    return mock


@pytest.fixture
def app(ownership, monkeypatch) -> FastAPI:
    monkeypatch.setattr(chat, "scan_chat_message", lambda text, _sid=None: text)
    application = FastAPI()
    application.include_router(chat.router, prefix="/api")
    application.dependency_overrides[chat.get_current_user] = lambda: _USER
    application.dependency_overrides[_ORIGINAL_OWNERSHIP] = lambda: {"valid": True}
    application.state.chat_history_manager = MagicMock(get_session=AsyncMock(return_value={}))
    return application


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def lazy_workflow(monkeypatch):
    """Make the lazy initialiser build ``_Workflow``; reset its counters."""
    _Workflow.built, _Workflow.fail_initialize = 0, False
    monkeypatch.setattr(chat_workflow, "ChatWorkflowManager", _Workflow, raising=False)
    return _Workflow


def _error(response, status: int, category: str, operation: str, reason: str | None = None) -> dict:
    """Assert the boundary's envelope and return its ``details``."""
    assert response.status_code == status
    error = response.json()["detail"]["error"]
    assert (error["category"], error["details"]["operation"]) == (category, operation)
    assert error["code"].startswith("CHAT_")  # error_code_prefix="CHAT" on every handler covered here
    if reason is not None:
        assert error["details"]["reason"] == reason
    assert _LEAK not in response.text
    return error["details"]


def _operation(url: str) -> str:
    return "send_direct_chat_response" if url.endswith("/direct") else "send_chat_message_by_id"


def _events(response) -> list[dict]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


# --------------------------------------------------------------------- GET /chats


@pytest.fixture
def listing(app, monkeypatch) -> AsyncMock:
    monkeypatch.setattr(chat, "resolve_company_scope", AsyncMock(return_value=None))
    sessions = AsyncMock(return_value=[{"id": _SID, "title": "First"}])
    monkeypatch.setattr(chat, "list_user_sessions", sessions)
    return sessions


@pytest.mark.parametrize("url", ["/api/chats", "/api/chat/chats"])
def test_listing_returns_the_callers_sessions(client, app, listing, url) -> None:
    response = client.get(url)

    body = response.json()
    assert response.status_code == 200
    assert (body["success"], body["data"]) == (True, [{"id": _SID, "title": "First"}])
    assert body["message"] == "Chat sessions retrieved successfully"
    assert body["request_id"]
    listing.assert_awaited_once_with(app.state.chat_history_manager, "alice", None)


def test_listing_without_a_history_manager_is_a_500_envelope(client, app, listing) -> None:
    del app.state.chat_history_manager

    response = client.get("/api/chats")

    _error(response, 500, "server_error", "list_chats", "An internal error occurred")
    listing.assert_not_awaited()


def test_listing_that_raises_is_a_500_that_hides_the_cause(client, listing) -> None:
    listing.side_effect = RuntimeError(_LEAK)

    response = client.get("/api/chats")

    assert _error(response, 500, "server_error", "list_chats") == {"operation": "list_chats"}


# ------------------------------------------------------- POST /chat (process_chat_message)


@pytest.fixture
def turn(app, monkeypatch) -> SimpleNamespace:
    """Everything ``process_chat_message`` talks to, as doubles; its own flow stays real."""
    knowledge = AsyncMock()
    app.dependency_overrides[chat.provide_config_manager] = lambda: SimpleNamespace(chat_timeout=5.0)
    app.dependency_overrides[chat.provide_knowledge_base] = lambda: knowledge
    llm = MagicMock(chat=AsyncMock(side_effect=RuntimeError(_LEAK)))
    doubles = {
        "get_llm_service": MagicMock(return_value=llm),
        "_store_and_log_user_message": AsyncMock(return_value="user-1"),
        "_get_chat_context": AsyncMock(return_value=[]),
        "_build_llm_context": MagicMock(return_value=[]),
        "_resolve_chat_reasoning_effort": AsyncMock(return_value="auto"),
        "_apply_context_overflow": AsyncMock(return_value={}),
        "retrieve_citations": AsyncMock(return_value=[]),
        "_store_and_log_ai_response": AsyncMock(return_value="ai-1"),
    }
    for name, double in doubles.items():
        monkeypatch.setattr(chat, name, double)
    return SimpleNamespace(llm=llm, **doubles)


def _post_chat(client, content: str = "hello", session_id: str = _SID):
    return client.post("/api/chat", json={"content": content, "session_id": session_id})


def test_a_chat_turn_returns_the_assistant_reply_and_stores_it(client, turn, monkeypatch) -> None:
    reply = ({"content": "hi there", "metadata": {}}, None)
    monkeypatch.setattr(chat, "_generate_ai_response", AsyncMock(return_value=reply))

    response = _post_chat(client)

    body = response.json()
    assert response.status_code == 200
    assert (body["success"], body["message"]) == (True, "Message processed successfully")
    assert body["request_id"]
    data = body["data"]
    assert (data["content"], data["role"]) == ("hi there", "assistant")
    assert (data["session_id"], data["message_id"]) == (_SID, "ai-1")
    assert (data["citations"], data["grounding"]["grounded"]) == ([], False)
    turn._store_and_log_user_message.assert_awaited_once()
    assert turn._store_and_log_ai_response.await_args.args[0]["content"] == "hi there"


def test_a_failing_llm_is_answered_with_a_stored_fallback_reply(client, turn) -> None:
    response = _post_chat(client)

    data = response.json()["data"]
    assert response.status_code == 200
    assert data["content"].startswith("I encountered an error processing your message")
    assert _LEAK not in response.text
    stored = turn._store_and_log_ai_response.await_args.args[0]
    assert stored["content"] == data["content"]


def test_a_blank_chat_message_is_a_400(client, turn) -> None:
    response = _post_chat(client, content="   ")

    _error(response, 400, "validation", "send_message", "Message content cannot be empty")
    turn._store_and_log_user_message.assert_not_awaited()


def test_an_empty_chat_message_is_refused_by_the_schema_with_a_422(client, turn) -> None:
    assert _post_chat(client, content="").status_code == 422


def test_a_malformed_session_id_is_a_400_before_anything_is_stored(client, turn) -> None:
    response = _post_chat(client, session_id="../etc/passwd")

    _error(response, 400, "validation", "send_message", "Invalid session ID format")
    turn._store_and_log_user_message.assert_not_awaited()


def test_a_failure_while_processing_is_a_plain_500_with_no_request_id_detail(client, turn) -> None:
    turn._store_and_log_user_message.side_effect = RuntimeError(_LEAK)

    response = _post_chat(client)

    details = _error(response, 500, "server_error", "send_message")
    assert "request_id" not in details


# ------------------------------------------- the two streaming endpoints (SSE contract)


@pytest.mark.parametrize(("url", "body"), _SEND_REQUESTS)
def test_a_stream_carries_start_messages_and_end(client, app, lazy_workflow, url, body) -> None:
    workflow = _Workflow(items=[{"type": "response", "content": "ok"}])
    app.state.chat_workflow_manager = workflow

    response = client.post(url, json=body)

    events = _events(response)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    assert [e["type"] for e in events] == ["start", "response", "end"]
    assert events[0]["session_id"] == _SID
    call = workflow.calls[0]
    assert (call["session_id"], call["message"], call["auth_role"]) == (_SID, body["message"], "user")
    assert call["auth_scope"]["org_id"] is None and "user_id" in call["auth_scope"]


@pytest.mark.parametrize(("url", "body"), _SEND_REQUESTS)
def test_a_stream_that_fails_midway_ends_in_an_error_event(client, app, lazy_workflow, url, body) -> None:
    app.state.chat_workflow_manager = _Workflow(error=RuntimeError(_LEAK))

    response = client.post(url, json=body)

    events = _events(response)
    assert response.status_code == 200
    assert [e["type"] for e in events] == ["start", "error"]
    assert _LEAK not in response.text


@pytest.mark.parametrize(("url", "body"), _SEND_REQUESTS)
def test_the_workflow_manager_is_built_once_and_kept_on_app_state(client, app, lazy_workflow, url, body) -> None:
    assert client.post(url, json=body).status_code == 200
    assert client.post(url, json=body).status_code == 200

    assert lazy_workflow.built == 1
    assert isinstance(app.state.chat_workflow_manager, _Workflow)


@pytest.mark.parametrize(("url", "body"), _SEND_REQUESTS)
def test_a_workflow_manager_that_cannot_initialise_is_a_500_envelope(client, lazy_workflow, url, body) -> None:
    lazy_workflow.fail_initialize = True

    response = client.post(url, json=body)

    _error(response, 500, "server_error", _operation(url), "An internal error occurred")


# ---------------------------------------------------- POST /chats/{chat_id}/message


def test_an_empty_message_is_a_400_before_any_service_is_touched(client, app, lazy_workflow) -> None:
    response = client.post(_MESSAGE_URL, json={"message": ""})

    _error(response, 400, "validation", "send_chat_message_by_id", "Message content is required")
    assert lazy_workflow.built == 0


def test_a_missing_chat_history_manager_is_a_500_envelope(client, app, lazy_workflow, monkeypatch) -> None:
    app.state.chat_workflow_manager = _Workflow()
    monkeypatch.setattr(chat, "get_chat_history_manager", lambda _request: None)

    response = client.post(_MESSAGE_URL, json={"message": "hello"})

    _error(response, 500, "server_error", "send_chat_message_by_id", "An internal error occurred")


def test_the_message_context_carries_language_and_the_model_override(client, app, lazy_workflow) -> None:
    workflow = _Workflow()
    app.state.chat_workflow_manager = workflow

    client.post(_MESSAGE_URL, json={"message": "hallo", "language": "de", "context": {"model": "m-1"}})

    context = workflow.calls[0]["context"]
    assert (context["language"], context["model"]) == ("de", "m-1")
    assert isinstance(context["thinking_mode_enabled"], bool)


# --------------------------------------------------------------- POST /chat/direct


def test_a_direct_response_by_a_non_owner_is_refused_with_the_ownership_status(client, app, ownership) -> None:
    ownership.side_effect = HTTPException(status_code=403, detail="not yours")
    workflow = _Workflow()
    app.state.chat_workflow_manager = workflow

    response = client.post("/api/chat/direct", json={"message": "yes", "chat_id": _SID})

    assert response.status_code == 403
    assert workflow.calls == []


def test_a_direct_response_without_a_chat_id_is_a_422(client) -> None:
    assert client.post("/api/chat/direct", json={"message": "yes"}).status_code == 422


def test_a_direct_response_hands_remember_choice_to_the_workflow(client, app, ownership, lazy_workflow) -> None:
    workflow = _Workflow()
    app.state.chat_workflow_manager = workflow

    client.post("/api/chat/direct", json={"message": "yes", "chat_id": _SID, "remember_choice": True})

    assert workflow.calls[0]["context"] == {"remember_choice": True}
    assert ownership.await_args.args[0] == _SID


def test_a_direct_stream_failure_reports_the_approval_error(client, app, lazy_workflow) -> None:
    app.state.chat_workflow_manager = _Workflow(error=RuntimeError(_LEAK))

    response = client.post("/api/chat/direct", json={"message": "yes", "chat_id": _SID})

    assert _events(response)[-1]["content"] == "Error processing command approval"
