# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The orchestrator's start-up model check passes for a working model, thinking or not (#24583)."""

import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from constants.threshold_constants import LLMDefaults
from llm_shared.models import THINK_OFF_IF_CAPABLE, LLMRequest, LLMResponse, LLMSettings
from llm_shared.providers.ollama import OllamaRequestExecutor
from llm_shared.streaming import StreamingManager
from orchestrator import Orchestrator


def _answer(content: str = "", **fields) -> LLMResponse:
    return LLMResponse(content=content, model="m", provider="ollama", **fields)


def _orchestrator(chat: AsyncMock) -> Orchestrator:
    orch = Orchestrator.__new__(Orchestrator)
    orch.llm_service = SimpleNamespace(chat=chat, is_provider_healthy=AsyncMock(return_value=(True, None)))
    orch.config = SimpleNamespace(orchestrator_llm_model="m")
    orch.config_manager = SimpleNamespace(get_default_llm_model=lambda: "fallback")
    return orch


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response, works",
    [
        (_answer("Hello"), True),  # an ordinary model
        (_answer("", finish_reason="length"), True),  # a thinking model cut before any text
        (_answer("", finish_reason="stop"), False),  # empty without reaching the limit
        (_answer("", error="model not found"), False),
        (_answer("", finish_reason="length", error="cut off"), False),
    ],
)
async def test_the_probe_verdict(response, works):
    chat = AsyncMock(return_value=response)

    assert await _orchestrator(chat)._validate_llm_model("m") is works


@pytest.mark.asyncio
async def test_a_raised_exception_fails_the_probe():
    chat = AsyncMock(side_effect=RuntimeError("no route"))

    assert await _orchestrator(chat)._validate_llm_model("m") is False


@pytest.mark.asyncio
async def test_the_probe_is_short_uncached_and_asks_for_thinking_off():
    chat = AsyncMock(return_value=_answer("ok"))

    await _orchestrator(chat)._validate_llm_model("m")

    sent = chat.await_args.kwargs
    assert sent["metadata"] == {THINK_OFF_IF_CAPABLE: True}
    assert sent["max_tokens"] == LLMDefaults.MINIMAL_MAX_TOKENS
    assert sent["use_cache"] is False


@pytest.mark.asyncio
async def test_initialize_goes_on_to_start_the_blocked_plan_resumer():
    orch = _orchestrator(AsyncMock(return_value=_answer("", finish_reason="length")))
    orch.memory_manager = SimpleNamespace(initialize=AsyncMock())
    orch.agent_manager = SimpleNamespace(initialize=AsyncMock())
    resumer = SimpleNamespace(start=AsyncMock())
    orch._runner = SimpleNamespace(get_blocked_plan_resumer=lambda: resumer)

    await orch.initialize()

    resumer.start.assert_awaited_once()
    assert orch.is_running is True


@pytest.mark.asyncio
async def test_a_streamed_reply_cut_at_the_token_limit_says_length():
    lines = [
        {"message": {"content": "", "thinking": "hmm"}, "done": False},
        {"message": {"content": ""}, "done": True, "done_reason": "length"},
    ]

    @contextlib.asynccontextmanager
    async def _open(url, headers, data):
        async def _content():
            for line in lines:
                yield json.dumps(line).encode("utf-8")

        yield MagicMock(content=_content())

    executor = OllamaRequestExecutor(settings=LLMSettings(_env_file=None), streaming_manager=StreamingManager())
    executor.ollama_host = "http://ollama.invalid"
    executor._open_stream = _open
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="m")

    response = await executor.chat_completion(request)

    assert (response.content, response.error, response.finish_reason) == ("", None, "length")
