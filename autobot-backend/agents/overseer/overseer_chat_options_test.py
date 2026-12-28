# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both overseer Ollama calls send the shared chat-model options and keep_alive (#23217)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.overseer.command_explanation_service import CommandExplanationService
from agents.overseer.overseer_agent import OverseerAgent
from autobot_shared.chat_model_context import chat_context_options, chat_keep_alive_field, note_chat_turn_model
from autobot_shared.ssot_chat_graph_settings import ChatGraphSettings
from autobot_shared.ssot_config import config

_OPTIONS = {"num_ctx": 12345, "num_gpu": 7}
_KEEP_ALIVE = {"keep_alive": "42m"}


def _overseer():
    return OverseerAgent(session_id="s"), "agents.overseer.overseer_agent"


def _explainer():
    return CommandExplanationService(), "agents.overseer.command_explanation_service"


@pytest.mark.asyncio
@pytest.mark.parametrize("factory", [_overseer, _explainer])
async def test_call_llm_sends_shared_options_and_keep_alive(factory):
    service, module = factory()
    client = MagicMock()
    client.post_json = AsyncMock(return_value={"response": "ok"})
    with (
        patch.object(service, "_get_http_client", return_value=client),
        patch.object(service, "_get_ollama_endpoint", return_value="http://ollama/api/generate"),
        patch.object(service, "_get_model", return_value="chat-model"),
        patch(f"{module}.chat_context_options", return_value=dict(_OPTIONS)) as ctx,
        patch(f"{module}.chat_keep_alive_field", return_value=dict(_KEEP_ALIVE)) as alive,
    ):
        assert await service._call_llm("hi") == "ok"
    body = client.post_json.await_args.kwargs["json_data"]
    ctx.assert_called_once_with("chat-model")
    alive.assert_called_once_with("chat-model")
    assert body["options"]["num_ctx"] == 12345
    assert body["options"]["num_gpu"] == 7
    assert body["keep_alive"] == "42m"


@pytest.mark.asyncio
@pytest.mark.parametrize("factory", [_overseer, _explainer])
async def test_call_llm_body_matches_unmocked_helpers_with_env_keep_alive(factory, monkeypatch):
    """AC4: neither helper is mocked; AUTOBOT_LLM_KEEP_ALIVE reaches the body through the real settings read."""
    monkeypatch.setenv("AUTOBOT_LLM_KEEP_ALIVE", "17m")
    monkeypatch.setattr(config.llm, "llm_keep_alive", ChatGraphSettings().llm_keep_alive)
    service, _module = factory()
    client = MagicMock()
    client.post_json = AsyncMock(return_value={"response": "ok"})
    note_chat_turn_model("chat-model")
    try:
        with (
            patch.object(service, "_get_http_client", return_value=client),
            patch.object(service, "_get_ollama_endpoint", return_value="http://ollama/api/generate"),
            patch.object(service, "_get_model", return_value="chat-model"),
        ):
            assert await service._call_llm("hi") == "ok"
        expected_options = chat_context_options("chat-model")
        expected_alive = chat_keep_alive_field("chat-model")
    finally:
        note_chat_turn_model(None)
    body = client.post_json.await_args.kwargs["json_data"]
    assert ChatGraphSettings.model_fields["llm_keep_alive"].alias == "AUTOBOT_LLM_KEEP_ALIVE"
    assert isinstance(config.llm, ChatGraphSettings)  # LLMConfig subclasses ChatGraphSettings
    assert expected_alive == {"keep_alive": "17m"}
    assert body["keep_alive"] == "17m" == expected_alive["keep_alive"]
    assert "num_ctx" in expected_options
    assert {k: body["options"][k] for k in expected_options} == expected_options
