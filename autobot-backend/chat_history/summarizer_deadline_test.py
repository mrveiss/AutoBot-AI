# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The summariser's deadline, its think setting and its failure reasons (#23532)."""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.ollama_urls import ollama_generate_url
from chat_history import rolling_summary as rs
from chat_history.context_overflow import ConversationSummarizer, SummarizationFailed
from chat_history.summarization_prompt import SUMMARIZER_TIMEOUT_SECONDS, summarizer_deadline_seconds
from llm_shared.models import THINK_OFF_IF_CAPABLE, LLMRequest
from llm_shared.providers.ollama_provider import OllamaProvider


@pytest.mark.asyncio
async def test_a_timed_out_refresh_logs_its_reason_never_an_empty_error():
    gateway = MagicMock()

    async def hang(**_kw):
        await asyncio.sleep(30)

    gateway.chat = hang
    with patch("chat_history.summarization_prompt.SUMMARIZER_TIMEOUT_SECONDS", 0.05):
        with patch("chat_history.summarization_prompt.logger") as log:
            with pytest.raises(SummarizationFailed) as raised:
                await ConversationSummarizer(gateway=gateway).summarize_messages(
                    [{"role": "user", "content": "x"}], "m"
                )
    assert "timed out" in str(raised.value) and "0s deadline" in str(raised.value)
    assert "AUTOBOT_SUMMARIZER_TIMEOUT_SECONDS" in str(raised.value)
    assert str(raised.value).strip() != "summarization call failed:"
    log.error.assert_called_once()
    assert "deadline" in log.error.call_args.args[1]


async def _chat_kwargs(**call: Any) -> dict:
    gateway = _gateway()
    await ConversationSummarizer(gateway=gateway).summarize_messages(
        [{"role": "user", "content": "x"}], "m", max_tokens=200, **call
    )
    return gateway.chat.await_args.kwargs


@pytest.mark.asyncio
async def test_the_gateway_call_carries_the_deadline_as_timeout_and_asks_for_thinking_off():
    kwargs = await _chat_kwargs(background=True)
    assert kwargs["timeout"] == int(summarizer_deadline_seconds(200))
    assert kwargs["metadata"] == {THINK_OFF_IF_CAPABLE: True}


async def _sent_by_provider(metadata: dict, supports_thinking: bool) -> tuple:
    """The request the Ollama executor receives, and the (model, endpoint) the capability was read for."""
    provider = OllamaProvider({"default_model": "provider-model:9b", "base_url": "http://ollama.invalid"})
    delegate = MagicMock()
    delegate.chat_completion = AsyncMock(return_value=SimpleNamespace(error="stop here"))
    seen = AsyncMock(return_value=supports_thinking)
    request = LLMRequest(messages=[{"role": "user", "content": "x"}], metadata=metadata)
    with patch.object(provider, "_ensure_delegate", return_value=delegate):
        with patch("chat_workflow.reasoning_kwargs.resolve_model_supports_thinking", seen):
            await provider._chat_completion_impl(request)
    assert request.metadata == metadata, "the caller's request is not changed: a fallback hop decides again"
    return delegate.chat_completion.await_args.args[0], seen


@pytest.mark.asyncio
async def test_thinking_is_turned_off_for_the_providers_own_model_and_endpoint():
    sent, seen = await _sent_by_provider({THINK_OFF_IF_CAPABLE: True}, True)
    assert sent.metadata["think"] is False
    assert seen.await_args.args[0] == sent.model_name == "provider-model:9b"
    assert seen.await_args.args[1] == ollama_generate_url("http://ollama.invalid")


@pytest.mark.asyncio
async def test_a_non_thinking_model_gets_no_think_key():
    sent, _seen = await _sent_by_provider({THINK_OFF_IF_CAPABLE: True}, False)
    assert "think" not in sent.metadata


@pytest.mark.asyncio
async def test_a_request_that_did_not_ask_is_not_gated():
    sent, seen = await _sent_by_provider({}, True)
    assert "think" not in sent.metadata
    seen.assert_not_awaited()


def test_the_deadline_is_the_overhead_plus_the_cap_at_the_minimum_rate():
    with patch.multiple(
        "chat_history.summarization_prompt",
        SUMMARIZER_TIMEOUT_SECONDS=60.0,
        SUMMARIZER_MIN_TOKENS_PER_SECOND=2.0,
        SUMMARIZER_DEFAULT_MAX_TOKENS=500,
    ):
        assert summarizer_deadline_seconds(100) == 110.0  # 60 + 100 / 2
        assert summarizer_deadline_seconds(0) == 60.0  # boundary: no output, overhead only
        assert summarizer_deadline_seconds() == 310.0  # the default cap
    assert summarizer_deadline_seconds(500) > 60.0  # the old fixed deadline cut a 1 tok/s host at ~55 s


def test_the_lock_and_lease_outlive_one_full_call():
    from chat_history import context_overflow as co

    assert rs._LOCK_TTL_SECONDS > summarizer_deadline_seconds()
    assert co._COMPACTION_LEASE_TTL_MS == int(2000 * SUMMARIZER_TIMEOUT_SECONDS)


def _gateway() -> MagicMock:
    gateway = MagicMock()
    gateway.chat = AsyncMock(return_value=SimpleNamespace(content="S", error=None, usage=None))
    return gateway


def test_the_request_bound_is_the_60_second_default():
    assert SUMMARIZER_TIMEOUT_SECONDS == 60.0
    assert summarizer_deadline_seconds() > SUMMARIZER_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_auto_compaction_in_a_request_keeps_the_short_bound():
    from chat_history.context_overflow import ContextOverflowProtection

    protection, gateway = ContextOverflowProtection(), _gateway()
    protection.summarizer = ConversationSummarizer(gateway=gateway)
    protection.tracker = AsyncMock()
    await protection._create_summary("s", [{"role": "user", "content": "x"}] * 4, "m")
    assert gateway.chat.await_args.kwargs["timeout"] == int(SUMMARIZER_TIMEOUT_SECONDS)


@pytest.mark.asyncio
async def test_the_summarize_route_keeps_the_short_bound_whatever_length_is_asked():
    from api import chat

    gateway = _gateway()
    history = MagicMock()
    history.get_messages = AsyncMock(return_value=[{"message_id": "1", "role": "user", "content": "x"}])
    body = SimpleNamespace(session_id="s", message_ids=["1"], target_length=2000)
    with patch.object(chat, "validate_chat_ownership", AsyncMock()):
        with patch.object(chat, "get_chat_history_manager", return_value=history):
            with patch.object(chat, "provide_config_manager"):
                with patch("services.llm_service.get_llm_service", return_value=gateway):
                    await chat.summarize_conversation(body, MagicMock(), current_user={})
    assert gateway.chat.await_args.kwargs["timeout"] == int(SUMMARIZER_TIMEOUT_SECONDS)


@pytest.mark.asyncio
async def test_the_background_rolling_refresh_gets_the_cap_sized_deadline():
    gateway = _gateway()
    lock = SimpleNamespace(renew=AsyncMock())
    chunk = [(0, ("question", "answer"))]
    with patch.multiple(rs, chain_guard=MagicMock(return_value=""), turn_digest=MagicMock(return_value="")):
        with patch.object(rs, "_as_messages", return_value=[{"role": "user", "content": "x"}]):
            await rs._fold(lock, rs.SummaryEntry(built_at=0.0), chunk, "m", ConversationSummarizer(gateway=gateway), 1)
    assert gateway.chat.await_args.kwargs["timeout"] == int(summarizer_deadline_seconds())


@pytest.mark.asyncio
async def test_the_failure_backoff_starts_when_the_refresh_fails():
    """A 560 s call that times out must still be backed off: the stamp is taken after the call (#23532)."""
    stored: list = []
    lock = SimpleNamespace(summary_key="k", redis=MagicMock(), store=AsyncMock(side_effect=stored.append))
    clock = [0.0]

    async def slow_failure(*_a):
        clock[0] += 560.0
        raise SummarizationFailed("timed out")

    with patch.multiple(
        rs,
        _redis_op=AsyncMock(return_value=None),
        load_session_messages=AsyncMock(return_value=[{"role": "user", "content": "x"}]),
        _plan=MagicMock(return_value=(rs.SummaryEntry(), [object()])),
        _fold_chunks=slow_failure,
        _latest=AsyncMock(return_value=rs.SummaryEntry()),
    ):
        with patch.object(rs.time, "monotonic", lambda: clock[0]):
            await rs._refresh_locked(lock, "s", "m", MagicMock(), 1000.0)

    assert stored[-1].failed_at == 1560.0
