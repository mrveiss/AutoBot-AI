# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The summariser's deadline, its think setting and its failure reasons (#23532)."""

import asyncio
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chat_history import rolling_summary as rs
from chat_history.context_overflow import ConversationSummarizer, SummarizationFailed
from chat_history.summarization_prompt import SUMMARIZER_TIMEOUT_SECONDS, summarizer_deadline_seconds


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


async def _chat_kwargs(model: Optional[str], supports_thinking: bool, **call: Any) -> dict:
    gateway = MagicMock()
    gateway.chat = AsyncMock(return_value=SimpleNamespace(content="S", error=None, usage=None))
    with patch(
        "chat_workflow.reasoning_kwargs.resolve_model_supports_thinking", AsyncMock(return_value=supports_thinking)
    ):
        await ConversationSummarizer(gateway=gateway).summarize_messages(
            [{"role": "user", "content": "x"}], model, max_tokens=200, **call
        )
    return gateway.chat.await_args.kwargs


@pytest.mark.asyncio
async def test_the_gateway_call_carries_the_deadline_as_timeout_and_turns_thinking_off_for_a_thinking_model():
    kwargs = await _chat_kwargs("qwen3.5:9b", True, background=True)
    assert kwargs["timeout"] == int(summarizer_deadline_seconds(200))
    assert kwargs["metadata"] == {"think": False}


@pytest.mark.asyncio
async def test_no_model_named_gates_on_the_gateways_default_model():
    seen = AsyncMock(return_value=True)
    with patch("llm_shared.models.LLMSettings") as settings:
        settings.return_value.default_model = "default-thinker:9b"
        with patch("chat_workflow.reasoning_kwargs.resolve_model_supports_thinking", seen):
            gateway = MagicMock()
            gateway.chat = AsyncMock(return_value=SimpleNamespace(content="S", error=None, usage=None))
            await ConversationSummarizer(gateway=gateway).summarize_messages([{"role": "user", "content": "x"}], None)
    assert seen.await_args.args[0] == "default-thinker:9b"
    assert gateway.chat.await_args.kwargs["metadata"] == {"think": False}
    assert "model_name" not in gateway.chat.await_args.kwargs


@pytest.mark.asyncio
async def test_a_non_thinking_model_gets_no_think_key():
    kwargs = await _chat_kwargs("llama3.2:3b", False)
    assert "metadata" not in kwargs and kwargs["timeout"] == int(SUMMARIZER_TIMEOUT_SECONDS)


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


@pytest.mark.asyncio
async def test_a_stalled_capability_lookup_is_inside_the_deadline():
    gateway = MagicMock()
    gateway.chat = AsyncMock()

    async def stall(*_a, **_kw):
        await asyncio.sleep(30)

    with patch("chat_history.summarization_prompt.SUMMARIZER_TIMEOUT_SECONDS", 0.05):
        with patch("chat_workflow.reasoning_kwargs.resolve_model_supports_thinking", stall):
            with pytest.raises(SummarizationFailed, match="timed out"):
                await ConversationSummarizer(gateway=gateway).summarize_messages(
                    [{"role": "user", "content": "x"}], "m"
                )
    gateway.chat.assert_not_awaited()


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
