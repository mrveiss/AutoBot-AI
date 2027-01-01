# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat turn posts straight to Ollama, so it is refused while the provider switch points elsewhere (#23730)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

import chat_workflow
from chat_workflow import delegation, graph, llm_handler, turn_control
from chat_workflow.llm_handler import LLMHandlerMixin
from llm_shared.run_credentials import RunCredentialContext, set_run_credentials
from services import llm_default_route, llm_provider_switch
from services.llm_default_route import ProviderTurnRefused, ollama_turn_model, user_error_text
from services.llm_provider_switch import SWITCH_KEY, SWITCH_UNREADABLE
from testkit.awaitable_recorder import awaiting
from testkit.provider_switch_fakes import redis, store
from testkit.stored_chat_fakes import history_over, request_for, stored_message

_GENERIC = "I encountered an error processing your message. Please try again."


def _switched(monkeypatch, provider: str | None, model: str = "", *, down: bool = False) -> None:
    data = {SWITCH_KEY: f'{{"provider": "{provider}", "model": "{model}"}}'} if provider else {}
    monkeypatch.setattr(llm_provider_switch, "_SHARED", store(redis(data, down=down)))


def _turn(chosen: str = "turn-model", *, named: bool = False) -> str:
    return asyncio.run(ollama_turn_model(chosen, named=named))


@pytest.mark.parametrize(
    ("provider", "switch_model", "named", "sent"),
    [
        pytest.param(None, "", False, "turn-model", id="no-switch"),
        pytest.param("ollama", "switch-model", False, "switch-model", id="switched-to-ollama"),
        pytest.param("ollama", "switch-model", True, "turn-model", id="caller-named-the-model"),
        pytest.param("ollama", "", False, "turn-model", id="switch-without-a-model"),
    ],
)
def test_the_turn_s_model(monkeypatch, provider, switch_model, named, sent):
    _switched(monkeypatch, provider, switch_model)

    assert _turn(named=named) == sent


def test_a_switch_elsewhere_refuses_the_turn(monkeypatch):
    _switched(monkeypatch, "openai")

    with pytest.raises(ProviderTurnRefused, match="switched to openai") as raised:
        _turn(named=True)

    assert user_error_text(str(raised.value)) == str(raised.value)


def test_an_unreadable_setting_refuses_the_turn(monkeypatch):
    _switched(monkeypatch, None, down=True)

    with pytest.raises(ProviderTurnRefused) as raised:
        _turn()

    assert str(raised.value) == SWITCH_UNREADABLE


def test_a_run_with_its_own_keys_is_not_refused(monkeypatch):
    _switched(monkeypatch, "openai")

    async def run() -> str:
        set_run_credentials(RunCredentialContext({"openai": {"api_key": "k"}}))
        return await ollama_turn_model("turn-model", named=False)

    assert asyncio.run(run()) == "turn-model"


def test_another_error_keeps_the_generic_text():
    assert user_error_text("429 rate limit exceeded") == _GENERIC


def test_the_handler_selects_no_model_under_a_switch_elsewhere(monkeypatch):
    _switched(monkeypatch, "openai")
    handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
    handler._get_selected_model = MagicMock(return_value="turn-model")

    with pytest.raises(ProviderTurnRefused):
        asyncio.run(handler._select_turn_model(SimpleNamespace(metadata={})))


def test_the_graph_turns_a_refusal_into_the_turn_s_error():
    refusal = ProviderTurnRefused("The language model provider was switched to openai.")
    manager = SimpleNamespace(
        get_or_create_session=AsyncMock(), _prepare_llm_workflow_params=AsyncMock(side_effect=refusal)
    )
    streamed: list = []
    config = {"configurable": {"manager": manager, "stream_callback": awaiting(streamed)}}

    result = asyncio.run(graph.prepare_llm({"session_id": "s", "user_message": "q"}, config))

    message = {"type": "error", "content": str(refusal), "metadata": {"turn_final": True}}
    assert result == {"error": str(refusal), "workflow_messages": [message]}
    assert streamed == [message]


def test_the_chat_api_shows_the_switch_failure():
    from api.chat import _generate_ai_response

    failure = llm_default_route.switched_unavailable("openai")
    response = SimpleNamespace(error=failure, content="", metadata={})
    service = SimpleNamespace(chat=AsyncMock(return_value=response))

    reply, _ = asyncio.run(_generate_ai_response(service, [{"role": "user", "content": "q"}], "s", "r"))

    assert reply == {"content": failure, "role": "assistant"}


def test_the_summarize_route_is_tied_to_ollama(monkeypatch):
    from api import chat
    from chat_history import context_overflow

    seen: list = []

    def summarizer(gateway=None):
        seen.append(gateway)
        summary = SimpleNamespace(text="s", total_tokens=1)
        return SimpleNamespace(summarize_with_usage=AsyncMock(return_value=summary))

    history = history_over(stored_message("m1", "hi"))
    monkeypatch.setattr(context_overflow, "ConversationSummarizer", summarizer)
    monkeypatch.setattr(chat, "validate_chat_ownership", AsyncMock())
    monkeypatch.setattr(chat, "provide_config_manager", lambda: SimpleNamespace(get_selected_model=lambda: "m"))
    body = SimpleNamespace(session_id="s", message_ids=["m1"], target_length=None)

    asyncio.run(chat.summarize_conversation(body, request_for(history), current_user={}))

    assert [gateway._provider_name for gateway in seen] == [llm_default_route.OLLAMA_ONLY]


def _refusal(monkeypatch) -> None:
    _switched(monkeypatch, "openai")


def test_a_resumed_or_continued_turn_posts_nothing(monkeypatch):
    _refusal(monkeypatch)
    http = SimpleNamespace(post=AsyncMock())

    async def post() -> None:
        async with turn_control.capped_llm_post(http, "http://llm/api/generate", {"model": "m"}):
            pass

    with pytest.raises(ProviderTurnRefused):
        asyncio.run(post())

    http.post.assert_not_awaited()


_REFUSED = "The language model provider was switched to openai."


@pytest.mark.parametrize(
    ("failure", "told"),
    [
        pytest.param(ProviderTurnRefused(_REFUSED), _REFUSED, id="a-refusal-gives-its-reason"),
        pytest.param(aiohttp.ClientError("llm-host-9 said no"), "LLM error: Request failed", id="else-no-detail"),
    ],
)
def test_a_failed_model_call_is_the_turn_s_error(monkeypatch, failure, told):
    monkeypatch.setattr(graph, "_run_llm_iteration_plan", AsyncMock(side_effect=failure))
    streamed: list = []
    state = {"session_id": "s"}

    result = asyncio.run(
        graph._generate_response_planned(state, MagicMock(), MagicMock(), 1, [], awaiting(streamed), "step", 0.0)
    )

    assert result["error"] == told
    assert streamed == [{"type": "error", "content": told, "metadata": {"turn_final": True}}]


def _interpreter(monkeypatch) -> tuple[LLMHandlerMixin, SimpleNamespace]:
    """A handler with a real interpretation path up to the model call, and the HTTP client it would post with."""
    http = SimpleNamespace(post=AsyncMock(), post_json=AsyncMock())
    monkeypatch.setattr(llm_handler, "get_http_client", lambda: http)
    monkeypatch.setattr(llm_handler, "provide_config_manager", lambda: SimpleNamespace(get_selected_model=lambda: "m"))
    handler = LLMHandlerMixin()
    handler._build_interpretation_prompt = MagicMock(return_value="p")
    handler._get_interpretation_llm_options = MagicMock(return_value={})
    handler._save_to_chat_history = AsyncMock(return_value=True)
    return handler, http


def test_a_terminal_interpretation_tells_the_user_why_and_posts_nothing(monkeypatch):
    _refusal(monkeypatch)
    handler, http = _interpreter(monkeypatch)

    shown = asyncio.run(handler.interpret_terminal_command("ls", "out", "", 0, "s"))

    assert "switched to openai" in shown
    handler._save_to_chat_history.assert_awaited_once_with("s", shown)
    http.post.assert_not_awaited()
    http.post_json.assert_not_awaited()


@pytest.mark.parametrize("streaming", [False, True])
def test_a_tool_result_interpretation_posts_nothing(monkeypatch, streaming):
    _refusal(monkeypatch)
    handler, http = _interpreter(monkeypatch)

    async def run() -> list:
        stream = handler._interpret_command_results("ls", "out", "", 0, "http://llm", "m", streaming=streaming)
        return [chunk async for chunk in stream]

    assert asyncio.run(run()) == []
    handler._build_interpretation_prompt.assert_not_called()
    http.post.assert_not_awaited()
    http.post_json.assert_not_awaited()


def test_a_subagent_is_refused_before_its_loop_starts(monkeypatch):
    _refusal(monkeypatch)
    loop = MagicMock()
    manager = SimpleNamespace(_execute_llm_continuation_loop=loop)
    monkeypatch.setattr(chat_workflow, "get_chat_workflow_manager", lambda: manager, raising=False)

    with pytest.raises(ProviderTurnRefused, match="switched to openai"):
        asyncio.run(delegation._run_internal_subagent("task", "research_agent", 0))

    loop.assert_not_called()
