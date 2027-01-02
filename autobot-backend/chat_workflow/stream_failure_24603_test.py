# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An error inside the model's stream ends the chat turn and marks what was received (#24603).

Drives the real ``_collect_and_validate_llm_response`` -> ``_stream_llm_response`` chain; only the provider's HTTP
connection and the provider registry's side doors are doubles.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from async_chat_workflow import WorkflowMessage
from chat_history.messages import MessagesMixin
from chat_workflow import delegation
from chat_workflow.graph import route_after_generation
from chat_workflow.llm_handler import LLMHandlerMixin
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.models import LLMIterationContext
from chat_workflow.stream_failure import failed_stream_items
from testkit.fake_http_client import FakeHttpClient, FakeReply, FakeStreamBody, ollama_chunk

SEAM = "chat_workflow.llm_failover"
_CALL = '<TOOL_CALL name="execute_command" params=\'{"command": "ls"}\'>ls</TOOL_CALL>'
_ERROR = json.dumps({"error": "model runner stopped"}).encode() + b"\n"


def _ctx() -> LLMIterationContext:
    return LLMIterationContext(
        ollama_endpoint="http://provider/api/generate",
        selected_model="m",
        session_id="s1",
        terminal_session_id="t1",
        used_knowledge=False,
        rag_citations=[],
        workflow_messages=[],
        system_prompt="be brief",
        initial_prompt="hello",
    )


async def _run(lines: list[bytes]):
    """``(manager, ctx, yielded items)`` of one pass over a provider stream of *lines*."""
    manager, ctx = ChatWorkflowManager.__new__(ChatWorkflowManager), _ctx()
    http = FakeHttpClient(FakeReply(200, FakeStreamBody(lines)))
    store = MagicMock(is_degraded=AsyncMock(return_value=False))
    with (  # every lookup of the pass that would reach the budget store, Redis or the model host
        patch("chat_workflow.manager.budget_refusal_message", new=AsyncMock(return_value=None)),
        patch("chat_workflow.turn_control.ollama_turn_model", new=AsyncMock(return_value="m")),
        patch("chat_workflow.reasoning_kwargs.resolve_model_supports_thinking", new=AsyncMock(return_value=False)),
        patch(f"{SEAM}.send_point_notices", new=AsyncMock(return_value=[])),
        patch(f"{SEAM}.configured_provider", return_value=MagicMock(value="ollama")),
        patch(f"{SEAM}.get_degradation_store", return_value=store),
    ):
        items = [i async for i in manager._collect_and_validate_llm_response(http, "hello", 1, ctx)]
    return manager, ctx, items


@pytest.mark.asyncio
async def test_an_error_after_text_keeps_the_text_marked_and_runs_no_tool():
    manager, ctx, items = await _run([ollama_chunk(f"Half {_CALL}"), _ERROR])

    response, tool_calls, should_stop = items[-1]
    assert (response, tool_calls, should_stop) == (f"Half {_CALL}", [], True)
    live = [m for m in items[:-1] if isinstance(m, WorkflowMessage)]
    assert live[-1].metadata["finish_reason"] == "incomplete"
    chat_mgr = MagicMock()
    chat_mgr._build_message_dict = lambda *a, **k: MessagesMixin._build_message_dict(None, *a, **k)
    batch = manager._build_persist_batch(chat_mgr, ctx.workflow_messages, [response], "m", None, False)
    replies = [e for e in batch if e["sender"] == "assistant"]
    assert [e["metadata"]["finish_reason"] for e in replies] == ["incomplete"]


@pytest.mark.asyncio
async def test_an_error_as_the_first_line_is_the_error_answer_not_an_empty_reply():
    _manager, _ctx_, items = await _run([_ERROR])

    assert items[-1] == (None, [], True)
    shown = [m for m in items[:-1] if isinstance(m, WorkflowMessage) and m.type == "error"]
    assert [m.content for m in shown] == ["I encountered an error processing your message. Please try again."]


@pytest.mark.asyncio
async def test_an_interpretation_whose_stream_fails_is_closed_as_incomplete_without_raising():
    handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
    handler._interpretation_think = AsyncMock(return_value={})
    lines = [ollama_chunk("It lists"), _ERROR, ollama_chunk("never read")]
    http = FakeHttpClient(FakeReply(200, FakeStreamBody(lines)))

    with patch("chat_workflow.llm_handler.get_http_client", return_value=http):
        chunks = [c async for c in handler._interpret_streaming("http://provider/api/generate", "m", "p", {})]

    assert [c.content for c in chunks] == ["It lists", ""]
    assert chunks[-1].metadata["finish_reason"] == "incomplete"


@pytest.mark.asyncio
async def test_markup_alone_then_an_error_is_the_error_answer():
    """Text that cleans to nothing left neither a reply nor an error."""
    _manager, _ctx_, items = await _run([ollama_chunk(_CALL), _ERROR])

    assert items[-1] == (None, [], True)
    assert [m.type for m in items[:-1] if isinstance(m, WorkflowMessage)][-1] == "error"


@pytest.mark.asyncio
async def test_a_turn_whose_stream_failed_is_persisted_without_reflection_or_judging():
    _manager, ctx, _items = await _run([ollama_chunk("Half"), _ERROR])
    messages = [m.to_dict() for m in ctx.workflow_messages]

    assert route_after_generation({"workflow_messages": messages, "tool_calls": []}) == "persist_conversation"
    assert route_after_generation({"workflow_messages": [], "tool_calls": []}) == "reflect_on_response"


@pytest.mark.asyncio
async def test_a_subagent_whose_stream_failed_does_not_return_a_finished_result():
    async def loop(ctx):
        ctx.workflow_messages.extend(failed_stream_items({"error": "x"}, "Half", MagicMock())[0][:1])
        yield (["Half"], [], None)

    manager = SimpleNamespace(_execute_llm_continuation_loop=loop)
    target = {"ollama_endpoint": "http://provider/api/generate", "selected_model": "m"}
    with (
        patch("chat_workflow.get_chat_workflow_manager", return_value=manager),
        patch.object(delegation, "_subagent_target", new=AsyncMock(return_value=target)),
        pytest.raises(RuntimeError, match="incomplete"),
    ):
        await delegation._run_internal_subagent("task", "research_agent", 0)
