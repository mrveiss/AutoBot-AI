# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One Ollama request, one model, on the chat and the stream path alike (#23502).

``POST /api/chat`` and ``POST /api/chat/stream`` both pass ``model_name=None`` when the client names no model.
The blocking path reached the executor, which fell back to ``LLMSettings.default_model``. The stream path
checked only this provider's own ``default_model`` setting, which is empty unless configured, and raised
``No model specified for Ollama streaming``. Both now resolve through ``OllamaProvider._model_for``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from llm_shared.models import LLMRequest, LLMResponse
from llm_shared.providers.ollama_provider import OllamaProvider

_CONFIGURED = "configured-chat-model"


class _Executor:
    """The provider's delegate, recording the model each path hands to Ollama."""

    def __init__(self) -> None:
        self.settings = SimpleNamespace(default_model=_CONFIGURED)
        self.ollama_host = None
        self.models: dict[str, str | None] = {}

    async def chat_completion(self, request: LLMRequest) -> LLMResponse:
        self.models["chat"] = request.model_name
        return LLMResponse(content="", error="recorded")  # an error reply skips provider metadata

    async def stream_text(self, request: LLMRequest, model: str):
        self.models["stream"] = model
        yield "a"


def _provider(**settings) -> tuple[OllamaProvider, _Executor]:
    provider = OllamaProvider(settings=settings)
    provider._base_url = "http://ollama.test"
    provider._delegate = executor = _Executor()
    return provider, executor


async def _both_paths(provider: OllamaProvider, model_name: str | None) -> None:
    def request() -> LLMRequest:
        return LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name=model_name)

    await provider._chat_completion_impl(request())
    assert [text async for text in provider.stream_completion(request())] == ["a"]


@pytest.mark.asyncio
async def test_a_request_without_a_model_streams_on_the_model_chat_uses():
    """The failing case: the stream path used to raise here while the chat path ran the configured model."""
    provider, executor = _provider()

    await _both_paths(provider, None)

    assert executor.models == {"chat": _CONFIGURED, "stream": _CONFIGURED}


@pytest.mark.asyncio
async def test_a_provider_default_model_setting_wins_on_both_paths():
    """Before, only the stream (and structured-mode) path read this setting; chat ignored it."""
    provider, executor = _provider(default_model="provider-pinned")

    await _both_paths(provider, None)

    assert executor.models == {"chat": "provider-pinned", "stream": "provider-pinned"}


@pytest.mark.asyncio
async def test_the_requests_own_model_wins_on_both_paths():
    provider, executor = _provider(default_model="provider-pinned")

    await _both_paths(provider, "asked-for")

    assert executor.models == {"chat": "asked-for", "stream": "asked-for"}
