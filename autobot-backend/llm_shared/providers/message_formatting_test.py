# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Byte-identical provider payloads across the #16815 formatter consolidation.

``_legacy_*`` below are frozen verbatim copies of the per-provider inlined code that
``message_formatting.py`` replaced. Every provider's real request builder is driven over
the same conversations and its messages/system/tools JSON must equal the frozen output
byte for byte, so a change to the shared formatter that alters what a provider sends
fails here.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.ssot_hosted_models import hosted_default_model
from llm_shared.models import LLMRequest, LLMSettings, ToolDefinition
from llm_shared.providers.anthropic import AnthropicProvider
from llm_shared.providers.anthropic_format import split_system_and_chat
from llm_shared.providers.bedrock import BedrockProvider
from llm_shared.providers.cache_utils import sorted_for_cache
from llm_shared.providers.message_formatting import anthropic_tool_schemas, openai_function_tool_schemas
from llm_shared.providers.mistral import MistralProvider
from llm_shared.providers.ollama import OllamaRequestExecutor
from llm_shared.providers.openai import OpenAIProvider
from llm_shared.providers.vertexai import VertexAIProvider

_TOOLS = [
    ToolDefinition("get_weather", "Get the weather", {"type": "object", "properties": {"city": {"type": "string"}}}),
    ToolDefinition("noop", "", {}),
]
_IMAGE = [
    {"type": "text", "text": "what is this?"},
    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0="}},
]
_CONVERSATIONS = {
    "system_and_user": [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "hi"}],
    "multi_turn": [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "b"},
        {"role": "user", "content": "c"},
    ],
    "tool_call_and_result": [
        {"role": "user", "content": "weather in Paris?"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "function": {"name": "get_weather"}}]},
        {"role": "tool", "content": '{"temp": 21}', "tool_call_id": "t1"},
    ],
    "image_blocks": [{"role": "user", "content": _IMAGE}],
    "two_system_messages_last_wins": [
        {"role": "system", "content": "first"},
        {"role": "user", "content": "x"},
        {"role": "system", "content": "second"},
    ],
    "missing_role_and_content": [{"content": "no role"}, {"role": "assistant"}],
    "no_system": [{"role": "user", "content": "only"}],
    "unicode": [{"role": "user", "content": 'Rīga ☃ "quoted"'}],
}
_TOOL_CASES = {"no_tools": (None, None), "tools_auto": (_TOOLS, "auto"), "tools_no_choice": (_TOOLS, None)}

_PARAMS = [pytest.param(m, t, id=f"{cn}-{tn}") for cn, m in _CONVERSATIONS.items() for tn, t in _TOOL_CASES.items()]


def _legacy_split(messages: list) -> tuple[str, list]:
    system_content = ""
    chat_messages = []
    for msg in messages:
        if msg.get("role") == "system":
            system_content = msg.get("content", "")
        else:
            chat_messages.append({"role": msg.get("role", "user"), "content": msg.get("content", "")})
    return system_content, chat_messages


def _legacy_anthropic_tools(tools) -> List[Dict[str, Any]]:
    return [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]


def _legacy_openai_tools(tools) -> List[Dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
        for t in tools
    ]


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _sent(value: Any) -> str:
    """Providers whose send path runs ``sorted_for_cache`` are compared as sent (key-sorted)."""
    return _j(sorted_for_cache({"v": value})["v"])


def _request(messages, tools, tool_choice) -> LLMRequest:
    return LLMRequest(
        messages=messages, model_name="m", tools=tools, tool_choice=tool_choice, metadata={"enable_prompt_cache": False}
    )


@pytest.mark.parametrize(("messages", "tools"), _PARAMS)
def test_shared_helpers_equal_the_frozen_inlined_code(messages, tools) -> None:
    tools, _choice = tools
    assert _j(split_system_and_chat(messages)) == _j(_legacy_split(messages))
    if tools:
        assert _j(anthropic_tool_schemas(tools)) == _j(_legacy_anthropic_tools(tools))
        assert _j(openai_function_tool_schemas(tools)) == _j(_legacy_openai_tools(tools))


@pytest.mark.parametrize(("messages", "tools"), _PARAMS)
def test_anthropic_payload(messages, tools) -> None:
    tools, choice = tools
    kwargs, _headers, _ = AnthropicProvider(settings={"api_key": "k"})._build_request_kwargs(
        "m", _request(messages, tools, choice)
    )
    system, chat = _legacy_split(messages)
    assert _j(kwargs["messages"]) == _j(chat)
    assert kwargs.get("system") == (system or None)
    assert _j(kwargs.get("tools")) == _j(_legacy_anthropic_tools(tools) if tools else None)
    assert kwargs.get("tool_choice") == ({"type": choice} if tools and choice else None)


@pytest.mark.parametrize(("messages", "tools"), _PARAMS)
def test_bedrock_claude_payload(messages, tools) -> None:
    tools, choice = tools
    body = BedrockProvider(settings={})._build_claude_request(_request(messages, tools, choice))
    system, chat = _legacy_split(messages)
    assert _j(body["messages"]) == _j(chat)
    assert body.get("system") == (system or None)
    assert _j(body.get("tools")) == _j(_legacy_anthropic_tools(tools) if tools else None)
    assert body.get("tool_choice") == ({"type": choice} if tools and choice else None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("messages", "tools"), _PARAMS)
async def test_vertex_claude_payload(messages, tools) -> None:
    tools, choice = tools
    provider = VertexAIProvider(settings={})
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=RuntimeError("stop after capture"))
    provider._anthropic_vertex_client = client
    await provider._claude_chat_completion(_request(messages, tools, choice))
    sent = client.messages.create.call_args.kwargs
    system, chat = _legacy_split(messages)
    assert _sent(sent["messages"]) == _sent(chat)
    assert sent.get("system") == (system or None)
    assert "tools" not in sent  # the Vertex Claude path never sent tools; unchanged


@pytest.mark.parametrize(("messages", "tools"), _PARAMS)
def test_openai_compatible_payload(messages, tools) -> None:
    tools, choice = tools
    params = OpenAIProvider(settings={"api_key": "k"})._build_params(_request(messages, tools, choice), "m")
    assert _sent(params["messages"]) == _sent(messages)
    assert _sent(params.get("tools")) == _sent(_legacy_openai_tools(tools) if tools else None)


@pytest.mark.parametrize(("messages", "tools"), _PARAMS)
def test_mistral_payload(messages, tools) -> None:
    tools, choice = tools
    params = MistralProvider(settings={"api_key": "k"})._build_params(
        _request(messages, tools, choice), "m", stream=False
    )
    assert _j(params["messages"]) == _j(messages)
    assert _j(params.get("tools")) == _j(_legacy_openai_tools(tools) if tools else None)
    assert params.get("tool_choice") == (choice if tools else None)


def _as_ollama_takes_them(messages: list) -> list:
    """``/api/chat`` takes text content with the images beside it; every other message goes out unchanged."""
    with_image = {"role": "user", "content": "what is this?", "images": ["iVBORw0="]}
    return [with_image if msg.get("content") is _IMAGE else msg for msg in messages]


@pytest.mark.parametrize(("messages", "tools"), _PARAMS)
def test_ollama_payload(messages, tools) -> None:
    tools, choice = tools
    manager = MagicMock()
    manager.should_use_streaming.return_value = False
    provider = OllamaRequestExecutor(settings=LLMSettings(_env_file=None), streaming_manager=manager)
    data = provider.build_request_data(_request(messages, tools, choice), "llama3.1:8b", use_streaming=False)
    assert _j(data["messages"]) == _j(_as_ollama_takes_them(messages))
    assert _j(data.get("tools")) == _j(_legacy_openai_tools(tools) if tools else None)
    assert data.get("tool_choice") == (choice if tools else None)


# --- Bedrock's SDK blocks: no call of it runs on the event loop --------------------------------------------------------


class _BedrockSdk:
    """A Bedrock client that notes the thread of every blocking step and whether its stream was closed."""

    def __init__(self) -> None:
        self.threads: list[int] = []
        self.closed = threading.Event()

    def _noted(self, value: Any) -> Any:
        self.threads.append(threading.get_ident())
        return value

    def _events(self):
        for text in ("a", "b"):
            delta = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}
            yield self._noted({"chunk": {"bytes": json.dumps(delta).encode()}})

    def invoke_model(self, **_call: Any) -> Dict[str, Any]:
        answer = json.dumps({"content": [{"type": "text", "text": "ok"}]}).encode()
        return self._noted({"body": SimpleNamespace(read=lambda: self._noted(answer))})

    def invoke_model_with_response_stream(self, **_call: Any) -> Dict[str, Any]:
        body = MagicMock(close=self.closed.set)
        body.__iter__.side_effect = self._events
        return self._noted({"body": body})


def _bedrock(monkeypatch) -> tuple[BedrockProvider, _BedrockSdk, LLMRequest]:
    provider, sdk = BedrockProvider(settings={}), _BedrockSdk()
    monkeypatch.setattr(provider, "_ensure_runtime_client", lambda *a, **k: sdk)
    messages = [{"role": "user", "content": "hi"}]
    return provider, sdk, LLMRequest(messages=messages, model_name=hosted_default_model("bedrock"))


@pytest.mark.asyncio
async def test_a_bedrock_call_never_blocks_the_event_loop(monkeypatch) -> None:
    provider, sdk, request = _bedrock(monkeypatch)

    response = await provider._chat_completion_impl(request)
    chunks = [text async for text in provider.stream_completion(request)]

    assert (response.content, chunks) == ("ok", ["a", "b"])
    assert len(sdk.threads) == 5 and threading.get_ident() not in sdk.threads


@pytest.mark.asyncio
async def test_a_bedrock_stream_is_closed_when_its_reader_is_gone(monkeypatch) -> None:
    provider, sdk, request = _bedrock(monkeypatch)

    stream = provider.stream_completion(request)
    assert await anext(stream) == "a" and not sdk.closed.is_set()
    await stream.aclose()

    assert await asyncio.to_thread(sdk.closed.wait, 5), "the connection stays open after the reader is gone"


async def _leave_during_the_call(provider, sdk, request, answer) -> None:
    """Cancel the reader while the SDK call is under way, then let the call end with *answer*."""
    called, release = threading.Event(), threading.Event()

    def held(**call: Any) -> Dict[str, Any]:
        called.set()
        release.wait(5)
        return answer(**call)

    sdk.invoke_model_with_response_stream = held
    reader = asyncio.create_task(anext(provider.stream_completion(request)))
    assert await asyncio.to_thread(called.wait, 5)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader  # the cancellation does not wait for the SDK
    release.set()


@pytest.mark.asyncio
async def test_a_bedrock_stream_that_arrives_after_cancellation_is_closed(monkeypatch) -> None:
    provider, sdk, request = _bedrock(monkeypatch)

    await _leave_during_the_call(provider, sdk, request, sdk.invoke_model_with_response_stream)

    assert await asyncio.to_thread(sdk.closed.wait, 5), "the late response stays open"


@pytest.mark.asyncio
async def test_a_bedrock_call_that_fails_after_cancellation_is_not_reported_by_the_loop(monkeypatch) -> None:
    provider, sdk, request = _bedrock(monkeypatch)
    reported: List[Dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: reported.append(context))

    await _leave_during_the_call(provider, sdk, request, MagicMock(side_effect=RuntimeError("late failure")))
    others = asyncio.all_tasks() - {asyncio.current_task()}
    assert others, "the SDK call is no longer under way"
    await asyncio.wait(others, timeout=5)

    assert reported == []
