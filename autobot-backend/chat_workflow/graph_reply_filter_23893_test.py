# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat graph stores a reply without the internal instructions the model repeated in it (#23893)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from async_chat_workflow import WorkflowMessage
from chat_workflow import graph as graph_module
from chat_workflow import unfinished_turn
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.models import filter_internal_prompts

pytestmark = pytest.mark.asyncio

_ECHO = "**ORIGINAL USER REQUEST (analyze this to determine what's needed):**"
_CLEAN = "  rotate them weekly\n\n\n\nthen compress  "


async def _stored(replies: list) -> tuple:
    """``(history text, transcript replies)`` that the persist node stores for a turn with *replies*."""
    manager = SimpleNamespace(
        get_or_create_session=AsyncMock(return_value=SimpleNamespace(metadata={}, conversation_history=[])),
        _persist_turn=AsyncMock(return_value=None),
    )
    state = {"session_id": "s", "user_message": "q", "all_llm_responses": replies}
    with patch("chat_workflow.llm_handler._emit_loop_complete", AsyncMock()):
        await graph_module.persist_conversation(state, {"configurable": {"manager": manager}})
    args = manager._persist_turn.call_args.args
    return args[3], args[6]


async def test_the_graph_path_stores_an_echoed_instruction_in_neither_history_nor_transcript():
    history, transcript = await _stored([f"{_ECHO} rotate them weekly", "done"])

    assert history == "rotate them weekly\n\ndone"
    assert transcript == ["rotate them weekly", "done"]
    assert transcript[0] == filter_internal_prompts(f"{_ECHO} rotate them weekly")  # the older path's function


async def test_a_reply_without_such_text_is_stored_unchanged():
    history, transcript = await _stored([_CLEAN])

    assert (history, transcript) == (_CLEAN, [_CLEAN])


async def test_a_turn_that_did_not_finish_is_stored_without_the_echo_too():
    manager = SimpleNamespace(_persist_workflow_messages=AsyncMock())
    state = {"all_llm_responses": [f"{_ECHO} rotate them weekly"], "workflow_messages": []}

    with patch.object(unfinished_turn, "_checkpointed", AsyncMock(return_value=state)):
        await unfinished_turn.record_unfinished_turn(manager, None, "s", unfinished_turn.REASON_ERROR)

    assert manager._persist_workflow_messages.await_args.args[2] == ["rotate them weekly"]


async def test_an_answer_given_through_a_tool_is_stored_without_the_echo_and_tool_output_as_it_was():
    history = MagicMock()
    text = f"{_ECHO} rotate them weekly"
    messages = [WorkflowMessage(type=kind, content=text) for kind in ("response", "terminal_output")]

    ChatWorkflowManager._build_workflow_message_batch(MagicMock(), history, messages)

    stored = [call.args[:2] for call in history._build_message_dict.call_args_list]
    assert stored == [("assistant", "rotate them weekly"), ("system", text)]
