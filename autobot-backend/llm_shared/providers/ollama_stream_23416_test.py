# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A streamed Ollama chat turn is built by the same request path as a blocking one (#23416).

``OllamaProvider.stream_completion`` used to build its own ``/api/chat`` payload (model, messages, stream,
temperature, num_predict) and dropped ``num_ctx``, ``think``, ``keep_alive`` and ``num_gpu``, so a streamed turn
reloaded the resident model, and it discarded the final chunk's token counts. It now streams through
``OllamaRequestExecutor.stream_text``: ``build_request_data`` for the payload, ``iter_llm_stream`` for the chunks.
"""

from __future__ import annotations

import contextlib
import json
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlsplit

import pytest

from autobot_shared import chat_model_context as ctx
from autobot_shared import ssot_config
from autobot_shared.circuit_breaker import CircuitBreaker, CircuitBreakerConfig
from autobot_shared.ssot_constants import ModelConfig
from llm_shared import base_provider
from llm_shared.models import LLMRequest, LLMSettings
from llm_shared.providers.ollama import OllamaRequestExecutor
from llm_shared.providers.ollama_provider import OllamaProvider

_KEEP_ALIVE = "30m"
_NUM_GPU = 7


def _line(**fields) -> bytes:
    return json.dumps(fields).encode("utf-8")


_THINKING = _line(message={"content": "", "thinking": "hmm"}, done=False)
_DONE = _line(message={"content": ""}, done=True, prompt_eval_count=11, eval_count=5)


@pytest.fixture(autouse=True)
def _chat_model(monkeypatch):
    monkeypatch.setattr(ctx, "is_chat_model", lambda model: True)
    monkeypatch.setattr(ctx, "_host_has_nvidia_gpu", lambda: False)
    monkeypatch.delenv(ctx.CHAT_NUM_GPU_ENV, raising=False)
    monkeypatch.setattr(ssot_config.config.llm, "llm_keep_alive", _KEEP_ALIVE)


class _Wire:
    """The executor's one stream open, replaced by a recorder that serves ``lines`` and keeps the payload."""

    def __init__(self, lines: list[bytes]) -> None:
        self.lines = lines
        self.payloads: list[dict] = []
        self.urls: list[str] = []

    def install(self, executor: OllamaRequestExecutor) -> None:
        @contextlib.asynccontextmanager
        async def _open(url, headers, data):
            self.urls.append(url)
            self.payloads.append(data)

            async def _content():
                for line in self.lines:
                    yield line

            yield MagicMock(content=_content())

        executor._open_stream = _open


def _executor(wire: _Wire, **settings) -> OllamaRequestExecutor:
    executor = OllamaRequestExecutor(settings=LLMSettings(_env_file=None), streaming_manager=MagicMock())
    for name, value in settings.items():
        setattr(executor.settings, name, value)
    executor.ollama_host = "http://ollama.test"
    wire.install(executor)
    return executor


def _request(**metadata) -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="m", metadata=metadata, usage_sink={})


async def _drain(stream) -> list[str]:
    return [text async for text in stream]


@pytest.mark.asyncio
async def test_the_streamed_payload_is_the_blocking_payload_with_stream_on():
    wire = _Wire([_line(message={"content": "a"}, done=False), _DONE])
    executor = _executor(wire)
    request = _request(think=False, num_gpu=_NUM_GPU)

    await _drain(executor.stream_text(request, "m"))

    assert wire.payloads == [{**executor.build_request_data(request, "m", use_streaming=False), "stream": True}]
    sent = wire.payloads[0]
    assert sent["options"]["num_ctx"] == ModelConfig.CHAT_NUM_CTX  # the SSOT chat window, not LLM_CONTEXT_SIZE
    assert sent["options"]["num_gpu"] == _NUM_GPU
    assert sent["think"] is False
    assert sent["keep_alive"] == _KEEP_ALIVE


@pytest.mark.asyncio
async def test_text_arrives_chunk_by_chunk_and_the_sink_gets_the_done_chunks_counts_and_the_model():
    wire = _Wire([_line(message={"content": "Hel"}), _THINKING, _line(message={"content": "lo"}), _DONE])
    request = _request()

    chunks = await _drain(_executor(wire).stream_text(request, "m"))

    assert chunks == ["Hel", "lo"]
    assert request.usage_sink == {"model": "m", "prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}


@pytest.mark.asyncio
async def test_thinking_chunks_do_not_spend_the_content_cap_and_a_cut_with_no_answer_raises():
    executor = _executor(_Wire([_THINKING] * 10), max_total_chunks=3)
    with pytest.raises(RuntimeError, match="before any answer content"):
        await _drain(executor.stream_text(_request(), "m"))


@pytest.mark.asyncio
async def test_a_content_cap_ends_the_stream_after_the_text_already_yielded():
    lines = [_line(message={"content": str(i)}) for i in range(5)]
    executor = _executor(_Wire(lines), max_chunks=2)
    texts: list[str] = []
    with pytest.raises(RuntimeError, match="incomplete.*size limit"):  # #24603: a cut answer is never a finished one
        async for text in executor.stream_text(_request(), "m"):
            texts.append(text)
    assert texts == ["0", "1"]


@pytest.mark.asyncio
async def test_a_streamed_turn_carries_no_tools_because_a_stream_drops_tool_calls():
    wire = _Wire([_line(message={"content": "a"}), _DONE])
    request = _request()
    request.tools = [MagicMock()]

    await _drain(_executor(wire).stream_text(request, "llama3.1"))

    assert "tools" not in wire.payloads[0]


def test_a_request_with_its_own_num_ctx_keeps_it_over_the_chat_floor():
    wire = _Wire([])
    data = _executor(wire).build_request_data(_request(num_ctx=8192), "m", use_streaming=True)
    assert data["options"]["num_ctx"] == 8192


_ENV_HOST = "http://from-env.test"


def _origin(url: str) -> tuple[str, str]:
    """Scheme and host of a URL, compared exactly (a prefix match would accept a look-alike host)."""
    parts = urlsplit(url)
    return parts.scheme, parts.netloc


async def _hosts_used(executor: OllamaRequestExecutor, wire: _Wire) -> tuple[str, str]:
    """The URL the blocking path builds and the URL the stream path opens, for one executor."""
    blocking_url = executor._prepare_chat_request(_request())[0]
    await _drain(executor.stream_text(_request(), "m"))
    return blocking_url, wire.urls[0]


@pytest.mark.asyncio
async def test_a_configured_base_url_is_honoured_on_blocking_and_stream(monkeypatch):
    """#23416: the provider's base_url used to be overwritten by the env host on the blocking path only."""
    wire = _Wire([_line(message={"content": "a"}, done=False), _DONE])
    executor = _executor(wire)  # ollama_host is the provider-resolved base_url
    monkeypatch.setattr(executor, "get_host_from_env", lambda: _ENV_HOST)

    blocking_url, stream_url = await _hosts_used(executor, wire)

    assert _origin(blocking_url) == _origin(stream_url) == ("http", "ollama.test")


@pytest.mark.asyncio
async def test_with_no_configured_base_url_both_paths_use_the_env_host(monkeypatch):
    """Contrast: the same two paths fall back to the env host together when nothing is configured."""
    wire = _Wire([_line(message={"content": "a"}, done=False), _DONE])
    executor = _executor(wire)
    executor.ollama_host = None
    monkeypatch.setattr(executor, "get_host_from_env", lambda: _ENV_HOST)

    blocking_url, stream_url = await _hosts_used(executor, wire)

    assert _origin(blocking_url) == _origin(stream_url) == _origin(_ENV_HOST)


def _capped(explicit: bool) -> LLMRequest:
    """A request carrying a 2048 cap, set by the caller (explicit) or filled from a task default."""
    return LLMRequest(
        messages=[{"role": "user", "content": "hi"}], model_name="m", max_tokens=2048, max_tokens_explicit=explicit
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True], ids=["task-default", "caller-set"])
async def test_num_predict_is_sent_only_for_a_callers_own_max_tokens_on_both_paths(explicit):
    """#23416: a task default never caps a reply (a thinking model counts its thinking in num_predict); an
    explicit max_tokens caps blocking and stream alike."""
    wire = _Wire([_line(message={"content": "a"}, done=False), _DONE])
    executor = _executor(wire)

    blocking = executor.build_request_data(_capped(explicit), "m", use_streaming=False)["options"]
    await _drain(executor.stream_text(_capped(explicit), "m"))
    streamed = wire.payloads[0]["options"]

    expected = {"num_predict": 2048} if explicit else {}
    assert {k: v for k, v in blocking.items() if k == "num_predict"} == expected
    assert {k: v for k, v in streamed.items() if k == "num_predict"} == expected


@pytest.mark.asyncio
async def test_a_blocking_turn_whose_stream_failed_after_text_carries_the_error_and_the_text():
    """#24603: the half answer used to come back as a complete one, with no error."""
    executor = _executor(_Wire([_line(message={"content": "Hel"}), _line(error="model runner stopped")]))

    response = await executor.chat_completion(_request())

    assert (response.content, response.error, response.finish_reason) == ("Hel", "model runner stopped", "incomplete")
    executor.streaming_manager.record_failure.assert_called_once_with("m")
    executor.streaming_manager.record_success.assert_not_called()


@pytest.mark.asyncio
async def test_a_blocking_turn_whose_connection_closed_early_carries_the_text_and_why():
    response = await _executor(_Wire([_line(message={"content": "Hel"})])).chat_completion(_request())

    assert (response.content, response.finish_reason) == ("Hel", "incomplete")
    assert "connection" in response.error


@pytest.mark.asyncio
@pytest.mark.parametrize(("lines", "healthy"), [(3, True), (1, False)], ids=["our-own-limit", "connection-ended"])
async def test_answers_cut_at_our_own_limit_keep_their_text_and_do_not_open_the_breaker(monkeypatch, lines, healthy):
    """An answer longer than ``max_chunks`` says nothing about the provider. Contrast: a connection that ends does."""
    provider = OllamaProvider(settings={"base_url": "http://ollama.test"})
    breaker = CircuitBreaker("cut-answers", CircuitBreakerConfig(failure_threshold=2, timeout=None))
    monkeypatch.setattr(provider, "_completion_circuit_breaker", lambda: breaker)
    gate = MagicMock(evaluate=AsyncMock(return_value=None), record=AsyncMock())
    monkeypatch.setattr(base_provider, "get_token_budget_gate", lambda: gate)

    for _ in range(2):
        provider._delegate = _executor(_Wire([_line(message={"content": "Hel"})] * lines), max_chunks=1)
        response = await provider._guarded_completion(_request())
        assert (response.content, response.finish_reason) == ("Hel", "incomplete")
        assert (response.error is None) is healthy

    assert breaker.is_rejecting is not healthy


@pytest.mark.asyncio
async def test_a_plain_answer_cut_at_the_token_limit_says_length():
    executor = _executor(_Wire([]))
    executor.streaming_manager.should_use_streaming.return_value = False
    body = {"message": {"content": ""}, "done": True, "done_reason": "length"}
    executor.non_streaming_request = AsyncMock(return_value=body)

    response = await executor.chat_completion(_request())

    assert (response.content, response.error, response.finish_reason) == ("", None, "length")
