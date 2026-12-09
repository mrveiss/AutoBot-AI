# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The BaseProvider chokepoint refuses a cloud provider while AUTOBOT_DISABLE_EXTERNAL_APIS is on (#19822)."""

from __future__ import annotations

import socket
from typing import AsyncIterator, List

import pytest

from autobot_shared.http_egress_guard import EgressBlockedError

from .base_provider import BaseProvider
from .models import LLMRequest, LLMResponse
from .provider_egress import assert_provider_egress_allowed


class _Probe(BaseProvider):
    """Records whether its SDK-facing methods ran."""

    def __init__(self, name: str, settings=None) -> None:
        super().__init__(settings=settings)
        self.provider_name = name
        self.sdk_calls = 0

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        self.sdk_calls += 1
        return LLMResponse(content="ok", model="m", provider=self.provider_name, request_id=request.request_id)

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        self.sdk_calls += 1
        yield "chunk"

    async def is_available(self) -> bool:
        return True

    async def list_models(self) -> List[str]:
        return []


def _req() -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="m")


@pytest.fixture
def switch_on(monkeypatch):
    monkeypatch.setenv("AUTOBOT_DISABLE_EXTERNAL_APIS", "true")


def _dns(monkeypatch, ip):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, 0, 0, "", (ip, 0))])


@pytest.mark.asyncio
async def test_cloud_provider_chat_is_refused_before_the_sdk(switch_on):
    provider = _Probe("anthropic")
    response = await provider.chat_completion(_req())
    assert "AUTOBOT_DISABLE_EXTERNAL_APIS" in (response.error or "")
    assert provider.sdk_calls == 0


@pytest.mark.asyncio
async def test_cloud_provider_stream_is_refused_before_the_sdk(switch_on):
    provider = _Probe("openai")
    with pytest.raises(EgressBlockedError):
        async for _ in provider.stream_completion(_req()):
            pytest.fail("a chunk was produced")
    assert provider.sdk_calls == 0


@pytest.mark.asyncio
async def test_local_provider_keeps_working(switch_on):
    provider = _Probe("ollama")
    assert (await provider.chat_completion(_req())).error is None
    assert [c async for c in provider.stream_completion(_req())] == ["chunk"]


@pytest.mark.asyncio
async def test_hosted_provider_on_a_private_base_url_keeps_working(switch_on, monkeypatch):
    _dns(monkeypatch, "10.1.2.3")
    await assert_provider_egress_allowed("custom_openai", {"base_url": "http://llm.internal.test/v1"})


@pytest.mark.asyncio
async def test_local_provider_pointed_at_a_public_host_is_refused(switch_on, monkeypatch):
    _dns(monkeypatch, "93.184.216.34")
    with pytest.raises(EgressBlockedError):
        await assert_provider_egress_allowed("ollama", {"base_url": "http://gpu.example.test:11434"})


@pytest.mark.asyncio
async def test_switch_off_cloud_provider_runs(monkeypatch):
    monkeypatch.delenv("AUTOBOT_DISABLE_EXTERNAL_APIS", raising=False)
    provider = _Probe("anthropic")
    assert (await provider.chat_completion(_req())).error is None
    assert provider.sdk_calls == 1


def test_a_non_async_generator_stream_override_is_refused_at_class_creation():
    with pytest.raises(TypeError, match="async generator"):

        class _Bad(BaseProvider):  # noqa: F841
            async def _chat_completion_impl(self, request):
                raise NotImplementedError

            async def stream_completion(self, request):  # coroutine, not a generator
                return None

            async def is_available(self) -> bool:
                return True

            async def list_models(self) -> List[str]:
                return []


@pytest.mark.asyncio
async def test_breaking_out_early_closes_the_inner_stream(monkeypatch):
    monkeypatch.delenv("AUTOBOT_DISABLE_EXTERNAL_APIS", raising=False)
    closed: list[bool] = []

    class _Closing(_Probe):
        async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
            try:
                yield "a"
                yield "b"
            finally:
                closed.append(True)

    stream = _Closing("ollama").stream_completion(_req())
    async for _ in stream:
        break
    await stream.aclose()
    assert closed == [True]


@pytest.mark.asyncio
async def test_ssot_url_that_is_public_is_refused_when_settings_have_no_base_url(switch_on, monkeypatch):
    from .providers import ollama_provider

    _dns(monkeypatch, "93.184.216.34")
    monkeypatch.setattr(ollama_provider, "get_ollama_url", lambda: "http://ollama.example.test:11434")
    provider = ollama_provider.OllamaProvider(settings={})
    response = await provider.chat_completion(_req())
    assert "AUTOBOT_DISABLE_EXTERNAL_APIS" in (response.error or "")
    with pytest.raises(EgressBlockedError):
        async for _ in provider.stream_completion(_req()):
            pytest.fail("a chunk was produced")
