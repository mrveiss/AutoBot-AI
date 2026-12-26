# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat turn posts straight to Ollama, so it is refused while the provider switch points elsewhere (#23730)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from chat_workflow import graph
from chat_workflow.llm_handler import LLMHandlerMixin
from llm_shared.run_credentials import RunCredentialContext, set_run_credentials
from services import llm_default_route, llm_provider_switch
from services.llm_default_route import SwitchRefused, ollama_turn_model, user_error_text
from services.llm_provider_switch import SWITCH_KEY, SWITCH_UNREADABLE
from testkit.provider_switch_fakes import redis, store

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

    with pytest.raises(SwitchRefused, match="switched to openai") as raised:
        _turn(named=True)

    assert user_error_text(str(raised.value)) == str(raised.value)


def test_an_unreadable_setting_refuses_the_turn(monkeypatch):
    _switched(monkeypatch, None, down=True)

    with pytest.raises(SwitchRefused) as raised:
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

    with pytest.raises(SwitchRefused):
        asyncio.run(handler._select_turn_model(SimpleNamespace(metadata={})))


def test_the_graph_turns_a_refusal_into_the_turn_s_error():
    refusal = SwitchRefused("The language model provider was switched to openai.")
    manager = SimpleNamespace(
        get_or_create_session=AsyncMock(), _prepare_llm_workflow_params=AsyncMock(side_effect=refusal)
    )
    streamed: list = []
    config = {"configurable": {"manager": manager, "stream_callback": streamed.append}}

    result = asyncio.run(graph.prepare_llm({"session_id": "s", "user_message": "q"}, config))

    message = {"type": "error", "content": str(refusal)}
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

    history = SimpleNamespace(get_messages=AsyncMock(return_value=[{"message_id": "m1", "content": "hi"}]))
    monkeypatch.setattr(context_overflow, "ConversationSummarizer", summarizer)
    monkeypatch.setattr(chat, "validate_chat_ownership", AsyncMock())
    monkeypatch.setattr(chat, "get_chat_history_manager", lambda: history)
    monkeypatch.setattr(chat, "provide_config_manager", lambda: SimpleNamespace(get_selected_model=lambda: "m"))
    body = SimpleNamespace(session_id="s", message_ids=["m1"], target_length=None)

    asyncio.run(chat.summarize_conversation(body, MagicMock(), current_user={}))

    assert [gateway._provider_name for gateway in seen] == [llm_default_route.OLLAMA_ONLY]
