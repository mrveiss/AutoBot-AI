# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A new turn starts from its own state, not from what the last one left in the checkpoint (#23891)."""

from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from langgraph.checkpoint.memory import MemorySaver

from chat_workflow import graph as graph_module
from chat_workflow.live_entry_uses_planner_20846_test import _manager
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.turn_reset import KEPT_ACROSS_TURNS, fresh_turn_state

pytestmark = pytest.mark.asyncio


def _initializing_manager() -> AsyncMock:
    return AsyncMock(_initialize_chat_session=AsyncMock(return_value=(None, "term", False)))


async def test_every_chat_state_field_is_reset_each_turn_or_kept_for_a_reason():
    """A new ``ChatState`` field fails here until someone decides which of the two it is."""
    state = {"session_id": "s", "user_message": "hi", "context": {}}

    update = await graph_module.initialize_session(state, {"configurable": {"manager": _initializing_manager()}})

    fields = set(graph_module.ChatState.__annotations__)
    assert set(fresh_turn_state()) <= set(update)
    assert set(update) <= fields, "a node sets a key ChatState does not declare"
    assert fields - set(update) - set(KEPT_ACROSS_TURNS) == set(), "reset it in turn_reset, or list why it is kept"
    assert set(KEPT_ACROSS_TURNS) <= fields, "a listed field no longer exists"
    assert not set(KEPT_ACROSS_TURNS) & set(fresh_turn_state())


async def test_each_turn_gets_its_own_containers():
    first, second = fresh_turn_state(), fresh_turn_state()
    first["workflow_messages"].append("x")

    assert second["workflow_messages"] == []


async def _fail_then_answer(manager: ChatWorkflowManager) -> list:
    """Two turns of one chat over a checkpointer: the model call fails in the first and answers in the second."""
    calls: list = []

    async def model(_self, _http, _prompt, _iteration, _ctx):
        calls.append(1)
        if len(calls) == 1:
            raise aiohttp.ClientError("model unreachable")
        yield {"type": "response", "content": "answer", "metadata": {}}
        yield ("answer", [], False)

    graph_module._compiled_graph = graph_module.build_chat_graph().compile(checkpointer=MemorySaver())
    try:
        with (
            patch.object(ChatWorkflowManager, "_run_llm_iteration_plan_only", model),
            patch.object(ChatWorkflowManager, "_bind_spill_run", lambda self, _sid: None),
            patch("autobot_shared.http_client.get_http_client", lambda: None),
            patch("chat_workflow.graph.attachment_prompt", AsyncMock(return_value="p")),
            patch("chat_workflow.plan_runner.planner_enabled", return_value=False),
        ):
            first = [m async for m in manager.process_message_stream("one-chat", "first question")]
            second = [m async for m in manager.process_message_stream("one-chat", "second question")]
    finally:
        graph_module._compiled_graph = None
    return [first, second]


async def test_the_turn_after_a_model_error_reaches_the_model_and_gets_a_reply():
    manager = _manager()
    manager._persist_turn = AsyncMock(return_value=None)

    first, second = await _fail_then_answer(manager)

    assert [m.content for m in first if m.type == "error"] == ["LLM error: Request failed"]
    assert any(m.type == "response" and m.content == "answer" for m in second)
    stored = manager._persist_workflow_messages.await_args_list[0].args[1]  # the failed turn is still stored
    assert [m.content for m in stored] == ["LLM error: Request failed"]
    manager._persist_turn.assert_awaited_once()
