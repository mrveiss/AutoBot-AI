# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a turn stores: a tool iteration's usage, an error turn's model, an approved command's record (#22123, #22018).

Each test drives the real code path and reads what it stored, not what the source says.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chat_history.messages import MessagesMixin
from chat_workflow import graph, tool_handler
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.stream_identity import streamed_prose_usage
from chat_workflow.tool_dispatch_guards import COMMAND_APPROVED_KEY
from chat_workflow.tool_handler import ToolHandlerMixin
from chat_workflow.unfinished_turn import _approval_records
from testkit.fake_http_client import FakeStreamBody

pytestmark = pytest.mark.asyncio

_USAGE = {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46}
_CALL = 'Let me look that up. <TOOL_CALL name="web_search" params=\'{"query": "x"}\'>search</TOOL_CALL>'


def _chat_mgr():
    """The part of the chat history a persist batch is built with; its message-dict builder is the real one."""
    mgr = MagicMock()
    mgr._build_message_dict = lambda *a, **k: MessagesMixin._build_message_dict(None, *a, **k)
    mgr.add_messages_batch = AsyncMock()
    return mgr


def _final_chunk(text: str) -> bytes:
    final = {"response": text, "done": True, "model": "model-a", "prompt_eval_count": 12, "eval_count": 34}
    return json.dumps(final).encode() + b"\n"


async def test_a_tool_calling_iteration_stores_the_usage_its_final_chunk_reported():
    """The tool call completes on the final chunk: that exit used to drop the counts (#22123 AC1)."""
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    response = SimpleNamespace(content=FakeStreamBody([_final_chunk(_CALL)]))

    items = [i async for i in manager._stream_llm_response(response, "model-a", "t1", False, [])]

    marker, llm_response, completed, _ = items[-1]
    assert completed is True and streamed_prose_usage([marker]) == _USAGE
    marker.metadata["iteration"] = 1
    chat_mgr = _chat_mgr()
    batch = manager._build_persist_batch(chat_mgr, [marker], [llm_response], "model-a", None, False)
    replies = [e for e in batch if e["sender"] == "assistant"]
    assert replies and all(e["metadata"]["usage"] == _USAGE for e in replies)


async def test_a_tool_iteration_whose_provider_reported_no_counts_stores_no_usage():
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    plain = json.dumps({"response": _CALL, "done": True}).encode() + b"\n"
    response = SimpleNamespace(content=FakeStreamBody([plain]))

    items = [i async for i in manager._stream_llm_response(response, "model-a", "t1", False, [])]

    assert items[-1][0] is None  # nothing is invented


async def test_a_reply_of_an_error_turn_is_stored_with_the_model_the_turn_ran_with():
    chat_mgr = _chat_mgr()
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    state = {
        "session_id": "s1",
        "error": "boom",
        "llm_params": {"selected_model": "model-a"},
        "workflow_messages": [
            {"type": "response", "content": "ran it", "metadata": {"message_type": "command_interpretation"}},
            {"type": "error", "content": "The model call failed.", "metadata": {}},
        ],
    }

    with patch("chat_history.ChatHistoryManager", return_value=chat_mgr):
        await graph._persist_error_turn(manager, state)

    stored = chat_mgr.add_messages_batch.await_args.args[1]
    reply, error = stored
    assert reply["metadata"]["model"] == "model-a"
    assert error["messageType"] == "error" and "model" not in error["metadata"]  # #24536: no model wrote it


def _handler(result: dict) -> ToolHandlerMixin:
    async def no_interpretation(*_args, **_kwargs):
        return
        yield  # pragma: no cover - makes this an async generator

    handler = ToolHandlerMixin.__new__(ToolHandlerMixin)
    handler.terminal_tool = MagicMock(active_sessions={"s1": object()}, execute_command=AsyncMock(return_value=result))
    handler._interpret_command_results = no_interpretation
    return handler


async def _run_command(monkeypatch, call: dict) -> list:
    monkeypatch.setattr(tool_handler, "_emit_before_tool_execute", AsyncMock(return_value=True))
    monkeypatch.setattr(tool_handler, "_emit_after_tool_execute", AsyncMock(return_value=""))
    result = {"status": "success", "stdout": "", "stderr": "", "return_code": 0}
    history: list = []
    handler = _handler(result)
    _ = [m async for m in handler._process_single_command(call, "s1", "t1", "http://x", "m", history, [])]
    return history


async def test_an_approved_command_is_recorded_as_approved_with_its_exit_code(monkeypatch):
    call = {"name": "execute_command", "params": {"command": "touch /tmp/x"}, COMMAND_APPROVED_KEY: True}

    history = await _run_command(monkeypatch, call)

    assert history[0]["approved"] is True and history[0]["return_code"] == 0
    [record] = _approval_records(history)  # the entry a turn that did not finish stores
    assert "Approved and run: touch /tmp/x" in record.content and "exit code 0" in record.content


async def test_a_command_nobody_approved_is_not_recorded_as_approved(monkeypatch):
    call = {"name": "execute_command", "params": {"command": "ls"}}

    history = await _run_command(monkeypatch, call)

    assert history[0]["approved"] is False
    assert _approval_records(history) == []
