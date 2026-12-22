# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for MCP tool wiring in OllamaRequestExecutor.
GH#7911
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.http_client import get_http_client
from llm_shared.models import LLMRequest, LLMSettings, ToolCall, ToolDefinition
from llm_shared.providers.ollama import OllamaRequestExecutor, _model_supports_tools

_TOOL = ToolDefinition(
    name="get_weather",
    description="Get the current weather",
    input_schema={"type": "object", "properties": {"location": {"type": "string"}}},
)


def _make_provider() -> OllamaRequestExecutor:
    settings = LLMSettings(_env_file=None)
    streaming_manager = MagicMock()
    streaming_manager.should_use_streaming.return_value = False
    return OllamaRequestExecutor(settings=settings, streaming_manager=streaming_manager)


def _make_request(model: str = "llama3.1", tools=None, tool_choice=None, structured_output=False) -> LLMRequest:
    return LLMRequest(
        messages=[{"role": "user", "content": "What is the weather in Paris?"}],
        model_name=model,
        tools=tools,
        tool_choice=tool_choice,
        structured_output=structured_output,
    )


# ---------------------------------------------------------------------------
# Capability guard
# ---------------------------------------------------------------------------


class TestModelSupportsTools:
    def test_capable_models_detected(self):
        assert _model_supports_tools("llama3.1:8b") is True
        assert _model_supports_tools("llama3.2:latest") is True
        assert _model_supports_tools("mistral-nemo") is True
        assert _model_supports_tools("qwen2.5:7b") is True

    def test_incapable_models_rejected(self):
        assert _model_supports_tools("llama2") is False
        assert _model_supports_tools("codellama") is False
        assert _model_supports_tools("phi3") is False

    def test_case_insensitive(self):
        assert _model_supports_tools("LLAMA3.1") is True
        assert _model_supports_tools("Mistral-Large") is True


# ---------------------------------------------------------------------------
# build_request_data — tool injection
# ---------------------------------------------------------------------------


class TestBuildRequestDataTools:
    def test_tools_injected_for_capable_model(self):
        provider = _make_provider()
        req = _make_request(model="llama3.1:8b", tools=[_TOOL])
        data = provider.build_request_data(req, "llama3.1:8b", use_streaming=False)

        assert "tools" in data
        assert len(data["tools"]) == 1
        fn = data["tools"][0]
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "get_weather"
        assert fn["function"]["description"] == "Get the current weather"
        assert "location" in fn["function"]["parameters"]["properties"]

    def test_tools_not_injected_for_incapable_model(self):
        provider = _make_provider()
        req = _make_request(model="llama2", tools=[_TOOL])
        data = provider.build_request_data(req, "llama2", use_streaming=False)

        assert "tools" not in data

    def test_tools_not_injected_when_no_tools_in_request(self):
        provider = _make_provider()
        req = _make_request(model="llama3.1:8b", tools=None)
        data = provider.build_request_data(req, "llama3.1:8b", use_streaming=False)

        assert "tools" not in data

    def test_tool_choice_forwarded_for_capable_model(self):
        provider = _make_provider()
        req = _make_request(model="llama3.1:8b", tools=[_TOOL], tool_choice="auto")
        data = provider.build_request_data(req, "llama3.1:8b", use_streaming=False)

        assert data.get("tool_choice") == "auto"

    def test_tool_choice_not_forwarded_for_incapable_model(self):
        provider = _make_provider()
        req = _make_request(model="llama2", tools=[_TOOL], tool_choice="auto")
        data = provider.build_request_data(req, "llama2", use_streaming=False)

        assert "tool_choice" not in data

    def test_format_json_suppressed_when_tools_present(self):
        provider = _make_provider()
        req = _make_request(model="llama3.1:8b", tools=[_TOOL], structured_output=True)
        data = provider.build_request_data(req, "llama3.1:8b", use_streaming=False)

        assert data["format"] == ""

    def test_format_json_set_when_structured_output_no_tools(self):
        provider = _make_provider()
        req = _make_request(model="llama3.1:8b", tools=None, structured_output=True)
        data = provider.build_request_data(req, "llama3.1:8b", use_streaming=False)

        assert data["format"] == "json"


# ---------------------------------------------------------------------------
# extract_tool_calls
# ---------------------------------------------------------------------------


class TestExtractToolCalls:
    def test_tool_calls_extracted(self):
        provider = _make_provider()
        response = {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_01",
                        "function": {"name": "get_weather", "arguments": {"location": "Paris"}},
                    }
                ],
            }
        }
        calls = provider.extract_tool_calls(response)

        assert len(calls) == 1
        tc = calls[0]
        assert isinstance(tc, ToolCall)
        assert tc.id == "call_01"
        assert tc.name == "get_weather"
        assert tc.arguments == {"location": "Paris"}

    def test_no_tool_calls_returns_empty(self):
        provider = _make_provider()
        response = {"message": {"role": "assistant", "content": "It's sunny."}}
        calls = provider.extract_tool_calls(response)

        assert calls == []

    def test_missing_message_returns_empty(self):
        provider = _make_provider()
        response = {"response": "some text"}
        calls = provider.extract_tool_calls(response)

        assert calls == []

    def test_multiple_tool_calls(self):
        provider = _make_provider()
        response = {
            "message": {
                "tool_calls": [
                    {"id": "c1", "function": {"name": "tool_a", "arguments": {"x": 1}}},
                    {"id": "c2", "function": {"name": "tool_b", "arguments": {"y": 2}}},
                ]
            }
        }
        calls = provider.extract_tool_calls(response)

        assert len(calls) == 2
        assert calls[0].name == "tool_a"
        assert calls[1].name == "tool_b"

    def test_missing_id_gets_uuid_fallback(self):
        provider = _make_provider()
        response = {
            "message": {
                "tool_calls": [
                    {"function": {"name": "tool_a", "arguments": {}}},
                ]
            }
        }
        calls = provider.extract_tool_calls(response)

        assert len(calls) == 1
        assert calls[0].id != ""
        assert len(calls[0].id) == 36  # uuid4 format


# ---------------------------------------------------------------------------
# build_response — tool_calls field
# ---------------------------------------------------------------------------


class TestBuildResponseToolCalls:
    def test_tool_calls_populated_in_response(self):
        provider = _make_provider()
        tc = ToolCall(id="c1", name="get_weather", arguments={"location": "Paris"})
        llm_resp = provider.build_response(
            content="",
            response={"model": "llama3.1"},
            model="llama3.1",
            processing_time=0.1,
            request_id="req-1",
            tool_calls=[tc],
        )

        assert llm_resp.tool_calls is not None
        assert len(llm_resp.tool_calls) == 1
        assert llm_resp.tool_calls[0].name == "get_weather"

    def test_no_tool_calls_when_omitted(self):
        provider = _make_provider()
        llm_resp = provider.build_response(
            content="Sunny!",
            response={"model": "llama3.1"},
            model="llama3.1",
            processing_time=0.1,
            request_id="req-2",
        )

        assert llm_resp.tool_calls is None


# ---------------------------------------------------------------------------
# _prepare_chat_request — streaming override and format gate
# ---------------------------------------------------------------------------


class TestPrepareCharRequestToolAwareness:
    def test_streaming_forced_off_for_capable_model_with_tools(self):
        """StreamingManager always returns True; must be overridden when tools active."""
        provider = _make_provider()
        provider.streaming_manager.should_use_streaming.return_value = True
        provider.ollama_host = "http://localhost:11434"  # canonical: ignore py-hardcoded-url — test fixture/mock URL, not an executable default

        req = _make_request(model="llama3.1:8b", tools=[_TOOL])
        _, _, _, use_streaming, data, _ = provider._prepare_chat_request(req)

        assert use_streaming is False
        assert data["stream"] is False

    def test_streaming_preserved_for_incapable_model(self):
        """Non-capable model with tools: streaming unchanged, tools not injected."""
        provider = _make_provider()
        provider.streaming_manager.should_use_streaming.return_value = True
        provider.ollama_host = "http://localhost:11434"  # canonical: ignore py-hardcoded-url — test fixture/mock URL, not an executable default

        req = _make_request(model="llama2", tools=[_TOOL])
        _, _, _, use_streaming, data, _ = provider._prepare_chat_request(req)

        assert use_streaming is True
        assert "tools" not in data

    def test_format_json_preserved_for_incapable_model_with_structured_output(self):
        """Incapable model with structured_output=True, tools=[...]: format=json must survive."""
        provider = _make_provider()
        provider.streaming_manager.should_use_streaming.return_value = False
        provider.ollama_host = "http://localhost:11434"  # canonical: ignore py-hardcoded-url — test fixture/mock URL, not an executable default

        req = _make_request(model="llama2", tools=[_TOOL], structured_output=True)
        _, _, _, _, data, _ = provider._prepare_chat_request(req)

        assert data["format"] == "json"
        assert "tools" not in data


class TestExecutorHasNoResolverOfItsOwn:
    def test_a_request_without_a_model_is_refused_not_defaulted(self):
        """#23502: the executor does not fall back to LLMSettings.default_model; the provider resolves it."""
        provider = _make_provider()
        provider.ollama_host = "http://localhost:11434"  # canonical: ignore py-hardcoded-url — test fixture/mock URL, not an executable default

        with pytest.raises(ValueError, match="resolved model_name"):
            provider._prepare_chat_request(_make_request(model=None))


# ---------------------------------------------------------------------------
# Session tracking — _get_session() must delegate to tracked_session() (#12119)
# ---------------------------------------------------------------------------


class TestSessionTracking:
    """OllamaRequestExecutor._get_session() participates in HTTPClientManager
    active-request tracking so a concurrent pool resize cannot close the shared
    session mid-stream (#12119). Uses the real singleton (only ``get_session``
    patched) so the true ``tracked_session()`` increment/decrement path runs.
    """

    async def test_get_session_delegates_to_tracked_session(self):
        provider = _make_provider()
        manager = get_http_client()
        provider._http_client = manager
        sentinel = MagicMock(closed=False)
        baseline = manager._active_requests

        with patch.object(manager, "get_session", new=AsyncMock(return_value=sentinel)):
            async with provider._get_session() as session:
                assert session is sentinel
                assert manager._active_requests == baseline + 1

        assert manager._active_requests == baseline, "counter must return to baseline after the CM exits"


class TestRequestNumCtx:
    """A request may carry its own context size (the verifier reusing the chat model, #21844)."""

    @pytest.fixture(autouse=True)
    def _not_the_chat_model(self, monkeypatch):
        """A model that is not the chat model keeps the settings default (the chat model's is #23416's test)."""
        monkeypatch.setattr("autobot_shared.chat_model_context.is_chat_model", lambda model: False)

    def test_metadata_num_ctx_overrides_the_settings_default(self):
        provider = _make_provider()
        req = _make_request()
        req.metadata["num_ctx"] = 8192
        assert provider.build_request_data(req, "llama3.1", use_streaming=False)["options"]["num_ctx"] == 8192

    def test_without_metadata_the_settings_num_ctx_is_kept(self):
        provider = _make_provider()
        data = provider.build_request_data(_make_request(), "llama3.1", use_streaming=False)
        assert data["options"]["num_ctx"] == provider.settings.num_ctx

    @pytest.mark.parametrize("use_streaming", [False, True])
    def test_temperature_is_an_option_on_both_paths_and_not_a_top_level_key(self, use_streaming):
        """Ollama /api/chat reads sampling from ``options`` only: a top-level temperature is ignored."""
        req = _make_request()
        req.temperature = 0.3

        data = _make_provider().build_request_data(req, "llama3.1", use_streaming=use_streaming)

        assert data["options"]["temperature"] == 0.3
        assert "temperature" not in data


class TestStreamCutWithNoAnswer:
    """#23416: a stream cut by a chunk cap before any answer token fails; it never yields an empty reply."""

    @staticmethod
    def _response(lines: list[bytes]):
        async def _gen():
            for line in lines:
                yield line

        return MagicMock(content=_gen())

    async def test_a_cap_cut_with_no_content_raises(self):
        provider = _make_provider()
        provider.settings.max_total_chunks = 3
        thinking = b'{"message": {"content": "", "thinking": "hmm"}}\n'

        with pytest.raises(RuntimeError, match="before any answer content"):
            await provider._process_stream_response(self._response([thinking] * 10), "req-1")

    async def test_the_stream_failure_reaches_the_llm_response_as_an_error_not_an_empty_reply(self):
        provider = _make_provider()
        provider.streaming_manager.should_use_streaming.return_value = True
        provider.stream_response = AsyncMock(side_effect=RuntimeError("stream ended before any answer content"))

        result = await provider.chat_completion(_make_request())

        assert result.error and "any answer content" in result.error
        assert result.content != "", "the failure text is never an empty stored reply"
