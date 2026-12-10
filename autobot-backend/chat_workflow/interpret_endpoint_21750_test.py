# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#21750: interpretation POSTs hit ``/api/generate`` once for either endpoint form."""

import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chat_workflow.interpretation_empty import log_interpretation_length, response_text
from chat_workflow.llm_handler import LLMHandlerMixin

_URL = "http://ollama.example:11434/api/generate"


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["http://ollama.example:11434", _URL])
async def test_interpret_non_streaming_posts_to_one_generate_path(endpoint):
    client = MagicMock()
    client.post_json = AsyncMock(return_value={"response": "ok"})
    with (
        patch("chat_workflow.llm_handler.get_http_client", return_value=client),
        patch("chat_workflow.llm_handler._emit_before_llm_call", AsyncMock(return_value=True)),
        patch("chat_workflow.llm_handler._emit_after_llm_response", AsyncMock(side_effect=lambda t, *a: t)),
    ):
        handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
        msgs = [m async for m in handler._interpret_non_streaming(endpoint, "m", "p", {}, "s")]
    assert client.post_json.await_args.args[0] == _URL
    assert msgs[0].content == "ok"


@pytest.mark.asyncio
async def test_interpretation_is_not_bound_by_the_ten_second_session_read_timeout():
    """A model answers in minutes: the POST carries the interpretation deadline, not the session's 10 s sock_read."""
    from chat_workflow.interpretation_guard import INTERPRETATION_TIMEOUT_SECONDS

    client = MagicMock()
    client.post_json = AsyncMock(return_value={"response": "ok"})
    with (
        patch("chat_workflow.llm_handler.get_http_client", return_value=client),
        patch("chat_workflow.llm_handler._emit_before_llm_call", AsyncMock(return_value=True)),
        patch("chat_workflow.llm_handler._emit_after_llm_response", AsyncMock(side_effect=lambda t, *a: t)),
    ):
        handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
        [m async for m in handler._interpret_non_streaming(_URL, "m", "p", {}, "s")]
    timeout = client.post_json.await_args.kwargs["timeout"]
    assert timeout.total == INTERPRETATION_TIMEOUT_SECONDS and timeout.sock_read is None


_THINKING_ONLY = {"response": "", "thinking": "hmm" * 10, "done_reason": "length", "eval_count": 512, "done": True}


def test_thinking_only_reply_warns_with_the_reason(caplog):
    with caplog.at_level(logging.WARNING):
        assert response_text(_THINKING_ONLY, "m") == ""
    assert "thinking_chars=30" in caplog.text and "done_reason='length'" in caplog.text


def test_runtime_error_in_the_body_is_named(caplog):
    with caplog.at_level(logging.WARNING):
        response_text({"error": "model requires more memory"}, "m")
    assert "model requires more memory" in caplog.text


def test_a_filled_reply_is_not_warned(caplog):
    with caplog.at_level(logging.WARNING):
        assert response_text({"response": "ok"}, "m") == "ok"
    assert not caplog.records


def test_empty_length_is_logged_as_a_warning_not_info(caplog):
    with caplog.at_level(logging.INFO):
        log_interpretation_length("")
        log_interpretation_length("text")
    assert [r.levelno for r in caplog.records] == [logging.WARNING, logging.INFO]


@pytest.mark.asyncio
async def test_non_streaming_thinking_only_reply_yields_nothing_and_warns(caplog):
    client = MagicMock()
    client.post_json = AsyncMock(return_value=_THINKING_ONLY)
    with (
        patch("chat_workflow.llm_handler.get_http_client", return_value=client),
        patch("chat_workflow.llm_handler._emit_before_llm_call", AsyncMock(return_value=True)),
        caplog.at_level(logging.WARNING),
    ):
        handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
        handler._interpretation_think = AsyncMock(return_value={})
        msgs = [m async for m in handler._interpret_non_streaming("http://h", "m", "p", {}, "s")]
    assert msgs == [] and "empty interpretation" in caplog.text


class _Lines:
    def __init__(self, chunks):
        self._lines = [json.dumps(c).encode() + b"\n" for c in chunks]

    def __aiter__(self):
        return self._aiter()

    async def _aiter(self):
        for line in self._lines:
            yield line


async def _stream(chunks, caplog):
    resp = MagicMock()
    resp.content = _Lines(chunks)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    client = MagicMock()
    client.post = AsyncMock(return_value=cm)
    with (
        patch("chat_workflow.llm_handler.get_http_client", return_value=client),
        patch("chat_workflow.llm_handler._emit_before_llm_call", AsyncMock(return_value=True)),
        patch("chat_workflow.llm_handler._emit_after_llm_response", AsyncMock(side_effect=lambda t, *a: t)),
        caplog.at_level(logging.WARNING),
    ):
        handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
        handler._interpretation_think = AsyncMock(return_value={})
        return [m async for m in handler._interpret_streaming("http://h", "m", "p", {}, "s")]


@pytest.mark.asyncio
async def test_streaming_thinking_only_reply_warns_with_thinking_size(caplog):
    chunks = [
        {"response": "", "thinking": "abcd"},
        {"response": "", "thinking": "ef", "done": True, "done_reason": "stop"},
    ]
    assert await _stream(chunks, caplog) == []
    assert "thinking_chars=6" in caplog.text and "done_reason='stop'" in caplog.text


@pytest.mark.asyncio
async def test_streaming_answer_is_yielded_without_warning(caplog):
    msgs = await _stream([{"response": "a"}, {"response": "b", "done": True}], caplog)
    assert "".join(m.content for m in msgs) == "ab" and not caplog.records


@pytest.mark.asyncio
async def test_guard_failure_is_logged_with_the_exception_type_even_when_its_message_is_empty(caplog):
    from chat_workflow.interpretation_guard import interpretation_never_fails_the_tool

    @interpretation_never_fails_the_tool
    async def boom():
        raise TimeoutError()
        yield  # pragma: no cover

    with caplog.at_level(logging.ERROR):
        assert [x async for x in boom()] == []
    assert "TimeoutError" in caplog.text
