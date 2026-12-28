# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A switch refusal is the turn's own error on every chat path: whole graph, resume, older path (#23730).

The graph, its routing, the turn control and ``capped_llm_post`` are real; the manager's I/O seams, the model pass
and the HTTP client are scripted.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

import chat_workflow
from async_chat_workflow import WorkflowMessage
from chat_workflow import delegation, final_pass, graph, plan_runner, stall_pending, turn_control
from chat_workflow.manager import ChatWorkflowManager
from llm_shared.run_credentials import RunCredentialContext, set_run_credentials
from services import llm_provider_switch
from services.llm_default_route import ProviderTurnRefused, ollama_turn_model
from services.llm_provider_switch import SWITCH_KEY
from testkit.provider_switch_fakes import redis, store

pytestmark = pytest.mark.asyncio


def _switched(monkeypatch, provider: str | None) -> None:
    data = {SWITCH_KEY: f'{{"provider": "{provider}", "model": ""}}'} if provider else {}
    monkeypatch.setattr(llm_provider_switch, "_SHARED", store(redis(data)))


def _http() -> SimpleNamespace:
    return SimpleNamespace(post=AsyncMock(return_value=MagicMock()), decrement_active=AsyncMock())


async def _post(http) -> None:
    async with turn_control.capped_llm_post(http, "http://llm.example.test/api/generate", {"model": "m"}):
        pass


def _manager() -> ChatWorkflowManager:
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    manager._active_streams = 0
    manager.sessions = {}
    manager.redis_client = SimpleNamespace(get=AsyncMock(return_value=None), set=AsyncMock())
    manager.rag_service = None
    manager.knowledge_service = None
    session = SimpleNamespace(metadata={}, conversation_history=[], kb_principal=lambda: None)

    async def intents(*args, **kwargs):
        yield False

    llm_ctx = SimpleNamespace(
        ollama_endpoint="e",
        selected_model="m",
        system_prompt="",
        initial_prompt="hi",
        used_knowledge=False,
        rag_citations=[],
    )

    async def prepare(*args, **kwargs):
        await ollama_turn_model("m", named=False)  # what the real preparation does before anything else
        return {"prompt": "hi", "lightweight_mode_used": False}

    manager._apply_session_role = AsyncMock(return_value={})
    manager._initialize_chat_session = AsyncMock(return_value=(session, "term", False))
    manager._persist_user_message = AsyncMock()
    manager._process_special_intents = intents
    manager.get_or_create_session = AsyncMock(return_value=session)
    manager._prepare_llm_workflow_params = prepare
    manager._create_llm_iteration_context = lambda *args, **kwargs: llm_ctx
    manager._persist_workflow_messages = AsyncMock()
    manager._build_and_log_continuation_prompt = lambda ctx, history: "continued"
    return manager


@pytest.fixture
def http(monkeypatch):
    """The compiled graph on a ``MemorySaver``, and the client every model pass posts with."""
    client = _http()
    monkeypatch.setattr(graph, "_compiled_graph", None)
    monkeypatch.setattr(graph, "get_redis_checkpointer", AsyncMock(return_value=MemorySaver()))
    monkeypatch.setattr(graph, "attachment_prompt", AsyncMock(return_value="p"))
    monkeypatch.setattr(plan_runner, "planner_enabled", lambda: False)
    monkeypatch.setattr("autobot_shared.http_client.get_http_client", lambda: client)
    return client


def _errors(messages: list) -> list:
    return [message.content for message in messages if message.type == "error"]


def _stored_errors(manager) -> list:
    return [_errors(call.args[1]) for call in manager._persist_workflow_messages.await_args_list]


def _answering(client):
    async def plan_pass(http_client, prompt, iteration, ctx):
        await _post(client)
        yield WorkflowMessage(type="response", content="done", metadata={})
        yield ("done", [], False)

    return plan_pass


async def test_a_refused_turn_is_shown_and_stored_once_and_the_next_one_works(monkeypatch, http):
    manager = _manager()
    manager._run_llm_iteration_plan_only = _answering(http)
    manager._process_message_stream_legacy = MagicMock()

    _switched(monkeypatch, "openai")
    refused = [message async for message in manager.process_message_stream("s", "q")]

    (shown,) = _errors(refused)
    assert "switched to openai" in shown
    assert _stored_errors(manager) == [[shown]]
    http.post.assert_not_awaited()
    manager._process_message_stream_legacy.assert_not_called()

    _switched(monkeypatch, None)
    answered = [message async for message in manager.process_message_stream("s", "again")]

    assert _errors(answered) == []
    assert "done" in [message.content for message in answered]
    http.post.assert_awaited()


async def test_a_turn_resumed_after_the_switch_changed_posts_nothing(monkeypatch, http):
    manager = _manager()

    async def plan_pass(http_client, prompt, iteration, ctx):
        await _post(http)
        yield ("", [{"name": "execute_command", "params": {"command": "ls"}}], False)

    async def dispatched(manager_, exec_ctx, state, tool_calls, iteration, messages, stream_cb):
        return [{"tool": "execute_command", "status": "success", "command": "ls"}], False

    manager._run_llm_iteration_plan_only = plan_pass
    monkeypatch.setattr(graph, "_tool_call_needs_approval", AsyncMock(return_value=True))
    monkeypatch.setattr(graph, "dispatch_approved_calls", dispatched)

    _switched(monkeypatch, None)
    paused = [message async for message in manager.process_message_stream("s", "q")]
    assert _errors(paused) == []
    http.post.assert_awaited_once()
    http.post.reset_mock()

    _switched(monkeypatch, "openai")
    compiled = await graph.get_compiled_graph(manager)
    (card,) = (await stall_pending.read_pause(manager, "s")).interrupts
    decision = {"approved": True, "card_id": card["id"]}
    turn = turn_control.stream_graph_turn(manager, compiled, "s", Command(resume=decision))
    resumed = [message async for message in turn]

    (shown,) = _errors(resumed)
    assert "switched to openai" in shown
    assert _stored_errors(manager) == [[shown]]
    http.post.assert_not_awaited()


async def test_the_older_path_shows_and_stores_the_refusal(monkeypatch):
    manager = _manager()
    _switched(monkeypatch, "openai")

    messages = [message async for message in turn_control.stream_legacy_turn(manager, "s", "q", {})]

    (shown,) = _errors(messages)
    assert shown.startswith("The language model provider was switched to openai")
    assert _stored_errors(manager) == [[shown]]


async def test_a_refusal_mid_loop_is_not_reworded(monkeypatch):
    manager = _manager()

    async def refuse(http_client, ctx):
        raise ProviderTurnRefused("The language model provider was switched to openai.")
        yield  # pragma: no cover - makes this an async generator like the real one

    manager._run_llm_iterations = refuse
    monkeypatch.setattr("autobot_shared.http_client.get_http_client", lambda: None)

    with pytest.raises(ProviderTurnRefused):
        _ = [item async for item in manager._execute_llm_continuation_loop(SimpleNamespace(workflow_messages=[]))]


async def test_a_run_with_its_own_keys_still_posts(monkeypatch):
    """The send-time check reads run credentials as the preparation's does."""
    client = _http()
    _switched(monkeypatch, "openai")
    set_run_credentials(RunCredentialContext({"openai": {"api_key": "k"}}))
    try:
        await _post(client)
    finally:
        set_run_credentials(None)

    client.post.assert_awaited_once()


async def test_a_refused_final_pass_is_the_turn_s_error_after_what_it_had(monkeypatch, http):
    manager = _manager()
    manager._run_llm_iteration_plan_only = _answering(http)
    _switched(monkeypatch, "openai")
    earlier = {"type": "tool_result", "content": "earlier output", "metadata": {}}
    state = {
        "session_id": "s",
        "terminal_session_id": "term",
        "user_message": "q",
        "llm_params": {"selected_model": "m", "ollama_endpoint": "e", "system_prompt": "", "initial_prompt": "hi"},
        "workflow_messages": [earlier],
        "iteration_count": 3,
    }
    streamed: list = []
    config = {"configurable": {"manager": manager, "stream_callback": streamed.append}}

    result = await final_pass.run_final_pass(state, config)

    refusal = {"type": "error", "content": result["error"]}
    assert "switched to openai" in result["error"]
    assert result["workflow_messages"] == [earlier, refusal]
    assert streamed == [refusal]
    http.post.assert_not_awaited()


async def test_a_delegate_refused_after_a_resume_is_said_and_stored_once(monkeypatch, http):
    manager = _manager()
    delegate = {"name": "delegate", "params": {"task": "t", "agent_type": "research_agent", "engine": "internal"}}

    async def plan_pass(http_client, prompt, iteration, ctx):
        await _post(http)
        yield ("", [dict(delegate)], False)

    async def tool_calls(calls, session_id, terminal_session_id, endpoint, model, ctx=None):
        async for message in manager._handle_delegate_tool(calls[0], [], ctx):
            yield message

    manager._run_llm_iteration_plan_only = plan_pass
    manager._process_tool_calls = tool_calls
    monkeypatch.setattr(graph, "_tool_call_needs_approval", AsyncMock(return_value=True))
    monkeypatch.setattr(delegation, "DELEGATION_ENABLED", True)
    monkeypatch.setattr(chat_workflow, "get_chat_workflow_manager", lambda: manager, raising=False)

    _switched(monkeypatch, None)
    _ = [message async for message in manager.process_message_stream("s", "q")]
    http.post.reset_mock()
    _switched(monkeypatch, "openai")
    compiled = await graph.get_compiled_graph(manager)
    (card,) = (await stall_pending.read_pause(manager, "s")).interrupts
    decision = {"approved": True, "card_id": card["id"]}
    turn = turn_control.stream_graph_turn(manager, compiled, "s", Command(resume=decision))
    resumed = [message async for message in turn]

    (shown,) = _errors(resumed)
    assert shown.startswith("The language model provider was switched to openai")
    assert _stored_errors(manager) == [[shown]]
    http.post.assert_not_awaited()


async def test_the_older_path_keeps_the_turn_s_tool_output_before_a_later_refusal(monkeypatch):
    manager = _manager()
    _switched(monkeypatch, None)
    manager._create_llm_iteration_context = lambda params, sid, tsid, message, collected, context: SimpleNamespace(
        workflow_messages=collected
    )

    async def one_tool_pass_then_refused(http_client, ctx):
        output = WorkflowMessage(type="tool_result", content="tool output", metadata={})
        ctx.workflow_messages.append(WorkflowMessage(type="response", content="", metadata={}))  # a stream marker
        ctx.workflow_messages.append(output)
        yield output
        raise ProviderTurnRefused("The language model provider was switched to openai.")

    manager._run_llm_iterations = one_tool_pass_then_refused
    monkeypatch.setattr("autobot_shared.http_client.get_http_client", lambda: None)

    messages = [message async for message in turn_control.stream_legacy_turn(manager, "s", "q", {})]

    (shown,) = _errors(messages)
    (stored,) = manager._persist_workflow_messages.await_args_list
    assert [message.content for message in stored.args[1]] == ["tool output", shown]
