# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""POST /api/chat/stream streams the model's text as it arrives and stores the reply with its real usage (#23416).

``_generate_llm_stream`` asked for ``llm_service.stream_response``, which ``LLMService`` does not have, so the route
never streamed: it always ran the blocking ``process_chat_message``. It now iterates ``LLMService.stream``.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.chat import router as chat_router
from auth_middleware import get_current_user
from llm_shared.types import LLMType

_USAGE = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}


@pytest.fixture(autouse=True)
def _own_chat(monkeypatch):
    """The routes' ownership check (#24482) is not what these tests drive."""
    monkeypatch.setattr("api.chat.validate_chat_ownership", AsyncMock(return_value={}))


class _FakeLLMService:
    """``LLMService.stream``: yields text only; model and usage come back through ``usage_sink``."""

    def __init__(self, chunks: list[str]) -> None:
        self.chunks = chunks
        self.calls: list[dict] = []

    async def stream(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        for chunk in self.chunks:
            yield chunk
        if self.chunks:
            kwargs["usage_sink"].update({"model": "llama-test", **_USAGE})


def _post(llm: _FakeLLMService, **extra_patches) -> tuple[list[dict], list[dict]]:
    """``(SSE events, replies the route stored)`` for one POST /api/chat/stream."""
    app = FastAPI()
    app.include_router(chat_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u-1"}
    stored: list[dict] = []

    async def _capture(ai_response, *_args):
        stored.append(ai_response)
        return "msg-1"

    manager = AsyncMock(get_session=AsyncMock(return_value={}))
    with (
        patch("api.chat.validate_chat_ownership", new=AsyncMock(return_value={})),
        patch("api.chat.get_chat_history_manager", return_value=manager),
        patch("api.chat.get_llm_service", return_value=llm),
        patch("api.chat._validate_session_id"),
        patch("api.chat._validate_and_pin_provider"),
        patch("api.chat._store_and_log_user_message", new=extra_patches.get("store_user", AsyncMock())),
        patch("api.chat._get_chat_context", new=AsyncMock(return_value=[])),
        patch("api.chat._build_llm_context", return_value=[{"role": "user", "content": "hi"}]),
        patch("api.chat._resolve_chat_reasoning_effort", new=AsyncMock(return_value="auto")),
        patch("api.chat._store_and_log_ai_response", new=_capture),
        patch("api.chat.handle_message_completion", new=AsyncMock(return_value={})),
    ):
        response = TestClient(app).post("/api/chat/stream", json={"content": "hi", "session_id": "sess-001"})
    assert response.status_code == 200
    lines = [line[len("data: ") :] for line in response.text.splitlines() if line.startswith("data: ")]
    return [json.loads(line) for line in lines], stored


def test_the_route_streams_a_chunk_event_per_text_chunk_and_stores_the_reply_with_real_usage():
    llm = _FakeLLMService(["the ", "answer"])

    events, stored = _post(llm)

    assert [e["content"] for e in events if e["type"] == "chunk"] == ["the ", "answer"]
    assert [e["type"] for e in events] == ["start", "chunk", "chunk", "end"]
    assert len(stored) == 1 and stored[0]["content"] == "the answer"
    assert stored[0]["metadata"]["usage"] == _USAGE
    assert stored[0]["metadata"]["model"] == "llama-test"
    assert stored[0]["metadata"]["message_type"] == "llm_response"
    assert events[-1]["message_id"] == "msg-1"
    assert llm.calls[0]["messages"] == [{"role": "user", "content": "hi"}]
    assert llm.calls[0]["conversation_id"] == "sess-001"
    assert llm.calls[0]["llm_type"] is LLMType.CHAT  # #23428: the CHAT tier, as the GUI workflow path asks


def test_the_callers_principal_reaches_the_stored_user_message():
    store_user = AsyncMock()

    _post(_FakeLLMService(["ok"]), store_user=store_user)

    assert store_user.await_args.args[-1] == "u-1"  # author_id, as /chat attributes it (#3282)


def test_an_unknown_provider_is_a_422_not_a_200_stream_with_an_error_event():
    from fastapi import HTTPException

    app = FastAPI()
    app.include_router(chat_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u-1"}
    unknown = HTTPException(status_code=422, detail="unknown provider")
    with (
        patch("api.chat.validate_chat_ownership", new=AsyncMock(return_value={})),
        patch("api.chat.get_chat_history_manager", return_value=AsyncMock()),
        patch("api.chat.get_llm_service", return_value=_FakeLLMService(["x"])),
        patch("api.chat._validate_session_id"),
        patch("api.chat._validate_and_pin_provider", side_effect=unknown),
    ):
        response = TestClient(app).post(
            "/api/chat/stream", json={"content": "hi", "session_id": "sess-001", "provider": "nope"}
        )

    assert response.status_code == 422


def test_a_stream_with_no_text_is_an_error_event_and_stores_no_empty_reply():
    events, stored = _post(_FakeLLMService([]))

    assert events[-1]["type"] == "error"
    assert not any(e["type"] == "end" for e in events)
    assert stored == []


def test_a_failing_stream_ends_in_an_error_event_and_stores_nothing():
    class _Failing(_FakeLLMService):
        async def stream(self, messages, **kwargs):
            raise RuntimeError("provider down")
            yield  # pragma: no cover -- makes this an async generator

    events, stored = _post(_Failing([]))

    assert events[-1]["type"] == "error" and stored == []


@pytest.mark.asyncio
class TestGenerateLlmStreamWiring:
    async def test_benign_message_reaches_the_llm_with_unchanged_content(self):
        """Basic passthrough check -- the scan itself now happens upstream in
        stream_message(), so by the time this generator runs, message.content
        is already the text to send."""
        from api.chat import _Turn
        from api.chat_streaming import _generate_llm_stream
        from api.schemas_chat import ChatMessage

        message = ChatMessage(content="Hello, how are you today?", session_id="sess-1")
        context = [{"role": "user", "content": message.content}]
        llm_service = MagicMock()
        seen = []

        async def _fake_stream(messages, **kwargs):
            seen.append(messages)
            yield "hi"

        llm_service.stream = _fake_stream
        turn = _Turn(None, [], context, "auto", (False, 0))

        with (
            patch("api.chat._store_and_log_ai_response", new=AsyncMock(return_value="m1")),
            patch("api.chat._apply_context_overflow", new=AsyncMock(return_value={})),
        ):
            events = [chunk async for chunk in _generate_llm_stream(message, MagicMock(), llm_service, "req-1", turn)]

        assert seen == [context]
        assert any('"type": "end"' in e for e in events)
        assert not any('"type": "error"' in e for e in events)


def test_the_reason_a_reply_ended_is_not_stored_among_its_token_counts():
    class _Cut(_FakeLLMService):
        async def stream(self, messages, **kwargs):
            yield "Hel"
            kwargs["usage_sink"].update({"model": "llama-test", "done_reason": "length", **_USAGE})

    events, stored = _post(_Cut([]))

    assert events[-1]["type"] == "end"
    assert stored[0]["metadata"]["usage"] == _USAGE


def test_text_sent_before_an_error_is_stored_marked_and_the_stream_says_so():
    """#24603: the half answer stays in the history, marked as incomplete."""

    class _Breaking(_FakeLLMService):
        async def stream(self, messages, **kwargs):
            yield "Hel"
            raise RuntimeError("model runner stopped")

    events, stored = _post(_Breaking([]))

    assert [e["type"] for e in events][-2:] == ["chunk", "error"]
    assert "incomplete" in events[-1]["content"] and events[-1]["metadata"]["finish_reason"] == "incomplete"
    assert [(m["content"], m["metadata"]["finish_reason"]) for m in stored] == [("Hel", "incomplete")]
