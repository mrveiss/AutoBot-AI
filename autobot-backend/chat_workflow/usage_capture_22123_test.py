# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every stored assistant reply carries token usage the provider reported, on every store path (#22123, #22018).

The provider read (streamed final chunk and non-streamed body), the call-only iteration that was cut off after its
command ran, and the unfinished-turn record that must carry the turn's model and per-iteration usage.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from async_chat_workflow import WorkflowMessage
from chat_workflow.reply_persistence import surviving_reply
from chat_workflow.stream_identity import streamed_prose_usage, usage_marker
from chat_workflow.unfinished_turn import record_unfinished_turn
from llm_shared.models import LLMSettings
from llm_shared.providers.ollama import OllamaRequestExecutor
from llm_shared.usage import ollama_usage
from utils.async_stream_processor import process_llm_stream

_USAGE = {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46}


class _Content:
    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for chunk in self._chunks:
            yield chunk


def test_ollama_usage_maps_both_counts_and_invents_nothing():
    assert ollama_usage({"prompt_eval_count": 12, "eval_count": 34}) == _USAGE
    assert ollama_usage({"eval_count": 5}) == {"prompt_tokens": 0, "completion_tokens": 5, "total_tokens": 5}
    assert ollama_usage({"done": True}) is None


@pytest.mark.asyncio
async def test_a_streamed_reply_reports_the_final_chunks_counts():
    """AC1: the done chunk's counts reach the caller through the stream processor (it used to drop them)."""
    final = b'{"done": true, "prompt_eval_count": 12, "eval_count": 34, "eval_duration": 1}\n'
    response = SimpleNamespace(content=_Content([b'{"message": {"content": "hi"}}\n', final]))
    sink: dict = {}

    content, ok, _ = await process_llm_stream(response, provider="ollama", usage_sink=sink)

    assert (content, ok, sink) == ("hi", True, _USAGE)


@pytest.mark.asyncio
async def test_a_stream_with_no_counts_leaves_the_sink_empty():
    response = SimpleNamespace(content=_Content([b'{"message": {"content": "hi"}}\n', b'{"done": true}\n']))
    sink: dict = {}
    await process_llm_stream(response, provider="ollama", usage_sink=sink)
    assert sink == {}


def _executor() -> OllamaRequestExecutor:
    return OllamaRequestExecutor(settings=LLMSettings(_env_file=None), streaming_manager=MagicMock())


def test_the_stored_llm_response_carries_usage_for_a_streamed_and_a_non_streamed_body():
    """AC1/AC2: ``/chat`` and ``/chat/stream`` build their reply from this LLMResponse."""
    executor = _executor()
    streamed = executor.build_response("hi", {"usage": dict(_USAGE)}, "m", 0.1, "r1")
    plain = executor.build_response("hi", {"prompt_eval_count": 12, "eval_count": 34}, "m", 0.1, "r2")
    none = executor.build_response("hi", {}, "m", 0.1, "r3")
    assert streamed.usage == _USAGE and plain.usage == _USAGE
    assert not none.usage, "no counts reported: usage stays absent, never zero"


def test_usage_marker_reads_through_the_same_mapping():
    marker = usage_marker({"done": True, "prompt_eval_count": 12, "eval_count": 34}, "model-a")
    assert streamed_prose_usage([marker]) == _USAGE
    assert usage_marker({"done": True}, "model-a") is None


def test_a_call_only_iteration_cut_off_after_its_command_keeps_its_usage_on_its_first_assistant_step():
    """#22018/#22123: no prose and no respond entry used to leave the iteration's usage nowhere."""
    terminal = {"sender": "system", "metadata": {}}
    step = {"sender": "assistant", "metadata": {"message_type": "command_approval_request"}}
    assert surviving_reply(None, [terminal, step]) is step
    assert surviving_reply(None, [terminal]) is None
    respond = {"sender": "assistant", "metadata": {"message_type": "respond_tool"}}
    assert surviving_reply(None, [step, respond]) is respond


class _Graph:
    def __init__(self, values):
        self._snapshot = SimpleNamespace(values=values, next=("persist_conversation",))

    async def aget_state(self, _config):
        return self._snapshot


@pytest.mark.asyncio
async def test_an_unfinished_turn_is_stored_with_its_model_its_iterations_and_its_usage_markers():
    meta = {"completed_type": "usage", "internal": True, "usage": _USAGE, "iteration": 1}
    marker = WorkflowMessage(type="segment_complete", content="", metadata=meta).to_dict()
    ran = {"type": "command_output", "content": "ok", "metadata": {"iteration": 1}}
    state = {
        "workflow_messages": [marker, ran],
        "execution_history": [],
        "llm_params": {"selected_model": "model-a"},
        "turn_id": "t-1",
    }
    manager = SimpleNamespace(_persist_workflow_messages=AsyncMock())

    await record_unfinished_turn(manager, _Graph(state), "s-1", "client_disconnect")

    call = manager._persist_workflow_messages.await_args
    assert call.kwargs["selected_model"] == "model-a" and call.kwargs["turn_id"] == "t-1"
    assert call.args[2] == [""], "iteration 1 is grouped so its usage is stamped, with no prose claimed"
    assert [m.type for m in call.args[1]][:2] == ["segment_complete", "command_output"], "the marker is kept"
