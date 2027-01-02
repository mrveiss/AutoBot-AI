# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A model failure inside a ``/v1`` stream is reported in the protocol's own form, and its usage recorded (#24603)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import anthropic_compat, openai_compat
from api.compat_stream import BROKEN_ANSWER_MESSAGE, openai_finish_reason
from utils.async_stream_processor import iter_llm_stream

_GENERATORS = {
    "openai": (openai_compat, openai_compat._stream_generator),
    "anthropic": (anthropic_compat, anthropic_compat._stream_generator_anthropic),
}


def _stream(monkeypatch, protocol: str, chunks: tuple[str, ...]):
    """``(the generator over a provider that fails after *chunks*, the token-usage write)``."""
    module, generator = _GENERATORS[protocol]
    usage = AsyncMock()
    monkeypatch.setattr(module, "record_token_usage", usage)
    monkeypatch.setattr(module, "get_cost_tracker", lambda: MagicMock(calculate_cost=MagicMock(return_value=0.5)))

    async def stream_completion(_request):
        for chunk in chunks:
            yield chunk
        raise RuntimeError("secret backend detail")

    provider = SimpleNamespace(provider_name="p", stream_completion=stream_completion)
    return generator(provider, object(), "id-1", "m"), usage


@pytest.mark.asyncio
async def test_the_openai_stream_ends_in_an_error_line_and_done_without_a_stop_chunk(monkeypatch):
    stream, usage = _stream(monkeypatch, "openai", ("Hello ",))

    lines = [line async for line in stream]

    assert lines[-1] == "data: [DONE]\n\n"
    assert json.loads(lines[-2].removeprefix("data: "))["error"]["message"] == BROKEN_ANSWER_MESSAGE
    assert '"finish_reason":"stop"' not in "".join(lines) and "secret" not in "".join(lines)
    usage.assert_awaited_once()
    assert usage.await_args.kwargs["output_tokens"] > 0
    assert usage.await_args.kwargs["success"] is False
    assert usage.await_args.kwargs["error_message"] == BROKEN_ANSWER_MESSAGE


@pytest.mark.asyncio
async def test_the_anthropic_stream_ends_in_an_error_event_without_message_stop(monkeypatch):
    stream, usage = _stream(monkeypatch, "anthropic", ("Hello ",))

    events = [event async for event in stream]

    assert events[-1].startswith("event: error\n") and BROKEN_ANSWER_MESSAGE in events[-1]
    assert "message_stop" not in "".join(events) and "secret" not in "".join(events)
    usage.assert_awaited_once()
    assert usage.await_args.kwargs["success"] is False
    assert usage.await_args.kwargs["error_message"] == BROKEN_ANSWER_MESSAGE


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
async def test_a_failure_before_any_text_records_no_spend(monkeypatch, protocol):
    stream, usage = _stream(monkeypatch, protocol, ())

    assert [line async for line in stream]
    usage.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("protocol", "told"), [("openai", "length"), ("anthropic", "max_tokens")])
async def test_an_answer_cut_by_its_token_limit_says_so_at_the_end_of_the_stream(monkeypatch, protocol, told):
    module, generator = _GENERATORS[protocol]
    monkeypatch.setattr(module, "record_token_usage", AsyncMock())
    monkeypatch.setattr(module, "get_cost_tracker", lambda: MagicMock(calculate_cost=MagicMock(return_value=0.0)))

    async def stream_completion(request):
        yield "Hello"
        request.usage_sink["done_reason"] = "length"

    provider = SimpleNamespace(provider_name="p", stream_completion=stream_completion)
    lines = [line async for line in generator(provider, SimpleNamespace(usage_sink={}), "id-1", "m")]

    assert f'"{told}"' in "".join(lines)


@pytest.mark.asyncio
@pytest.mark.parametrize(("protocol", "told"), [("openai", "length"), ("anthropic", "max_tokens")])
async def test_an_answer_cut_by_our_own_limit_ends_as_cut_and_not_as_an_error(monkeypatch, protocol, told):
    module, generator = _GENERATORS[protocol]
    usage = AsyncMock()
    monkeypatch.setattr(module, "record_token_usage", usage)
    monkeypatch.setattr(module, "get_cost_tracker", lambda: MagicMock(calculate_cost=MagicMock(return_value=0.0)))
    lines = [json.dumps({"message": {"content": text}}).encode() for text in ("a", "b")]

    async def content():
        for line in lines:
            yield line

    async def stream_completion(request):
        response = SimpleNamespace(content=content())
        async for text in iter_llm_stream(response, max_chunks=1, usage_sink=request.usage_sink):
            yield text

    provider = SimpleNamespace(provider_name="p", stream_completion=stream_completion)
    sent = "".join([line async for line in generator(provider, SimpleNamespace(usage_sink={}), "id-1", "m")])

    assert f'"{told}"' in sent and BROKEN_ANSWER_MESSAGE not in sent
    assert "success" not in usage.await_args.kwargs


def test_our_own_finish_reasons_are_mapped_into_each_protocols_set():
    assert [openai_finish_reason(r) for r in ("incomplete", "unknown", "length", None)] == [
        "length",
        "stop",
        "length",
        "stop",
    ]
    assert anthropic_compat._map_finish_reason("incomplete") == "max_tokens"
    assert anthropic_compat._map_finish_reason("unknown") == "end_turn"


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
async def test_a_client_that_stops_reading_at_the_error_event_still_leaves_a_record(monkeypatch, protocol):
    stream, usage = _stream(monkeypatch, protocol, ("Hello ",))

    async for event in stream:
        if BROKEN_ANSWER_MESSAGE in event:
            break
    await stream.aclose()

    usage.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
async def test_a_failed_recording_does_not_keep_the_error_event_back(monkeypatch, protocol):
    stream, usage = _stream(monkeypatch, protocol, ("Hello ",))
    usage.side_effect = OSError("store down")

    assert any(BROKEN_ANSWER_MESSAGE in event for event in [e async for e in stream])
