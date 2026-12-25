# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A provider built from a run's own settings uses only the credentials in them (#22652)."""

from __future__ import annotations

import importlib
import sys
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

import llm_shared.provider_oauth_credentials as oauth_mod
import services.provider_key_vault as vault_mod

from .ephemeral_providers import ephemeral_provider_classes
from .models import LLMRequest
from .provider_registry import ProviderRegistry

_CALLER = "http://caller.example.test:9"
_SERVER = "server-secret"
#: Every provider a run can build, and whether it sends a request to the run's address with the run's key.
_SENDS = {
    "anthropic": True,
    "bedrock": False,  # takes no address
    "custom_openai": True,
    "groq": True,
    "huggingface": True,
    "mistral": True,
    "nous_portal": True,
    "ollama": True,
    "openai": True,
    "openrouter": True,
    "vertexai": False,  # takes no address and no credentials from a run
    "vllm": False,  # refused: the engine runs in the process (#23885)
}
#: Not driven here: the AWS library has its own wire (its credential order is in bedrock.py, open in #23820).
_NOT_DRIVEN = {"bedrock"}
_ENVIRONMENT = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "GROQ_API_KEY",
    "HF_TOKEN",
    "HUGGINGFACE_API_TOKEN",
    "MISTRAL_API_KEY",
    "OPENAI_ADMIN_KEY",
    "OPENAI_API_KEY",
    "OPENAI_ORG_ID",
    "OPENAI_PROJECT_ID",
)


def _sdk_stubs(monkeypatch, sent: list) -> None:
    """``groq`` and ``vertexai`` record what they are built with; neither is needed to be installed."""
    groq = ModuleType("groq")

    def client(**kwargs):
        sent.append(("groq", repr(kwargs)))
        built = MagicMock()
        built.chat.completions.create = AsyncMock(side_effect=RuntimeError("stop"))
        return built

    groq.AsyncGroq = client
    vertex = ModuleType("vertexai")
    vertex.init = lambda **kwargs: sent.append(("vertexai.init", repr(kwargs)))
    models = ModuleType("vertexai.generative_models")
    models.Content = models.Part = models.GenerationConfig = models.GenerativeModel = MagicMock()
    for name, module in (("groq", groq), ("vertexai", vertex), ("vertexai.generative_models", models)):
        monkeypatch.setitem(sys.modules, name, module)


def _record_the_wire(monkeypatch, sent: list) -> None:
    """Every request any HTTP library would send, as ``(url, headers)``; nothing leaves."""

    async def httpx_send(_client, request, *_args, **_kwargs):
        sent.append((str(request.url), repr(dict(request.headers))))
        library = importlib.import_module(type(request).__module__.split(".")[0])
        return library.Response(400, json={}, request=request)

    for name in ("httpx", "httpx2"):
        try:
            monkeypatch.setattr(importlib.import_module(name).AsyncClient, "send", httpx_send)
        except ImportError:
            continue

    async def aiohttp_request(_session, _method, url, **kwargs):
        sent.append((str(url), repr(kwargs.get("headers"))))
        raise RuntimeError("stop")

    monkeypatch.setattr(aiohttp.ClientSession, "_request", aiohttp_request)


@pytest.fixture
def wire(monkeypatch):
    """A server that holds a key, a token and a sign-in for everything; returns what would leave it."""
    monkeypatch.delenv("AUTOBOT_DISABLE_EXTERNAL_APIS", raising=False)
    for name in _ENVIRONMENT:
        monkeypatch.setenv(name, _SERVER)
    for name in ("ANTHROPIC_CUSTOM_HEADERS", "OPENAI_CUSTOM_HEADERS", "GROQ_CUSTOM_HEADERS"):
        monkeypatch.setenv(name, f"x-gateway-key: {_SERVER}")
    monkeypatch.setattr(vault_mod, "resolve_provider_key", lambda *_a, **_kw: _SERVER)
    monkeypatch.setattr(oauth_mod, "resolve_signed_in_token", AsyncMock(return_value=_SERVER))
    sent: list = []
    _sdk_stubs(monkeypatch, sent)
    _record_the_wire(monkeypatch, sent)
    return sent


def _run_built(monkeypatch, name: str, settings: dict):
    provider = ProviderRegistry()._create_ephemeral_provider(name, settings)
    assert provider is not None
    module = sys.modules[type(provider).__module__]
    if hasattr(module, "resolve_provider_key"):
        monkeypatch.setattr(module, "resolve_provider_key", lambda *_a, **_kw: _SERVER)
    return provider


async def _send(name: str, provider) -> None:
    """One Gemini-shaped and one Claude-shaped request; a refusal or a failed call is fine, only the wire counts."""
    if name in _NOT_DRIVEN:
        return
    for model in ("m", "claude-m"):
        request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name=model)
        try:
            await provider._chat_completion_impl(request)
        except Exception:  # nosec B110 - the assertion is on what was sent
            pass


def test_every_provider_a_run_can_build_has_a_case():
    assert set(ephemeral_provider_classes()) == set(_SENDS)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_SENDS))
async def test_no_server_credential_goes_with_a_run_that_brings_none(wire, monkeypatch, name):
    provider = _run_built(monkeypatch, name, {"base_url": _CALLER, "model": "m"})

    await _send(name, provider)

    assert await provider._signed_in_token() is None
    assert await _run_built(monkeypatch, name, {"model": "m"})._signed_in_token() is None
    assert _SERVER not in repr(wire)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_SENDS))
async def test_a_run_with_its_own_key_sends_that_and_nothing_of_the_servers(wire, monkeypatch, name):
    provider = _run_built(monkeypatch, name, {"base_url": _CALLER, "model": "m", "api_key": "run-key"})

    await _send(name, provider)

    assert _SERVER not in repr(wire)
    if _SENDS[name]:
        assert "caller.example.test" in repr(wire)
        assert name == "ollama" or "run-key" in repr(wire)


@pytest.mark.asyncio
async def test_a_registered_custom_provider_keeps_the_system_key(monkeypatch):
    from .providers import custom_openai

    monkeypatch.setattr(custom_openai, "resolve_provider_key", lambda *_a: _SERVER)

    assert custom_openai.CustomOpenAIProvider(settings={"base_url": _CALLER})._resolve_api_key() == _SERVER


@pytest.mark.asyncio
@pytest.mark.parametrize("run_built", [True, False])
async def test_only_a_provider_the_operator_configured_starts_the_vllm_engine(monkeypatch, run_built):
    """#23885: the engine loads models inside the server, so a run's settings never reach it."""
    from .providers import vllm_base

    engine = MagicMock(return_value=MagicMock(initialize=AsyncMock()))
    monkeypatch.setattr(vllm_base, "VLLMProvider", engine)
    settings = {"model": "m"}
    provider = _run_built(monkeypatch, "vllm", settings) if run_built else vllm_base.VLLMBaseProvider(settings=settings)

    assert await provider.is_available() is not run_built
    assert engine.called is not run_built
