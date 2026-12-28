# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The address the external-API switch judges is the address the provider calls, for every provider (#23874)."""

from __future__ import annotations

import ast
import importlib
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.http_egress_guard import EgressBlockedError
from autobot_shared.testfile_names import is_test_filename

from .base_provider import BaseProvider
from .models import LLMRequest
from .provider_egress import assert_provider_egress_allowed, provider_base_url

_INTERNAL = "http://127.0.0.1:9"


def _request() -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="m")


@pytest.fixture
def switch_on(monkeypatch):
    monkeypatch.setenv("AUTOBOT_DISABLE_EXTERNAL_APIS", "true")
    monkeypatch.delenv("GROQ_BASE_URL", raising=False)

    def resolve(host, *_args, **_kwargs):
        address = "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"
        return [(socket.AF_INET, 0, 0, "", (address, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


def _groq_sdk(monkeypatch) -> list:
    """A stand-in ``groq`` package; returns the base URL each client was built with."""
    built: list = []
    sdk = ModuleType("groq")
    sdk.AsyncGroq = lambda **kwargs: built.append(kwargs.get("base_url")) or MagicMock()
    monkeypatch.setitem(sys.modules, "groq", sdk)
    return built


def _huggingface_http(monkeypatch) -> list:
    """Record every ``(url, headers)`` HuggingFace would post to; no network."""
    huggingface = _provider_module("huggingface")
    posted: list = []
    reply = MagicMock(status=200)
    reply.json = AsyncMock(return_value={"choices": [{"message": {"content": "ok"}}]})

    @asynccontextmanager
    async def response():
        yield reply

    async def post(url, headers=None, **_kwargs):
        posted.append((url, headers))
        return response()

    monkeypatch.setattr(huggingface, "get_http_client", lambda: MagicMock(post=post))
    return posted


async def _through_openai_sdk(provider, _monkeypatch) -> str:
    return str(provider._create_client_for_key("k").base_url)


async def _through_anthropic_sdk(provider, _monkeypatch) -> str:
    return str(provider._new_client(api_key="k").base_url)


async def _through_mistral_client(provider, _monkeypatch) -> str:
    return str(provider._ensure_client().base_url)


async def _through_ollama_executor(provider, _monkeypatch) -> str:
    return provider._ensure_delegate().ollama_host


async def _through_groq_sdk(provider, monkeypatch) -> str:
    built = _groq_sdk(monkeypatch)
    provider._create_client()
    return str(built[-1])


async def _through_huggingface_http(provider, monkeypatch) -> str:
    posted = _huggingface_http(monkeypatch)
    monkeypatch.setattr(provider, "_signed_in_token", AsyncMock(return_value=None))
    await provider._chat_completion_impl(_request())
    return posted[-1][0]


#: Providers that send to their ``base_url`` setting, with how to see where they really send.
_SENDS_TO_SETTING = {
    "AnthropicProvider": _through_anthropic_sdk,
    "CustomOpenAIProvider": _through_openai_sdk,
    "GroqProvider": _through_groq_sdk,
    "HuggingFaceProvider": _through_huggingface_http,
    "MistralProvider": _through_mistral_client,
    "NousPortalProvider": _through_openai_sdk,
    "OllamaProvider": _through_ollama_executor,
    "OpenAICompatibleProvider": _through_openai_sdk,
    "OpenAIProvider": _through_openai_sdk,
    "OpenRouterProvider": _through_openai_sdk,
}
#: Providers that send to no ``base_url`` setting, so the gate must never be given one for them.
_TAKES_NO_ADDRESS = {"BedrockProvider", "VertexAIProvider", "VLLMBaseProvider"}


def _provider_modules() -> dict[str, str]:
    """Every ``BaseProvider`` subclass defined in ``llm_shared/providers`` -> its module.

    Read from the source, so listing them imports nothing.
    """
    home: dict[str, str] = {}
    bases: dict[str, set[str]] = {}
    for path in sorted((Path(__file__).parent / "providers").glob("*.py")):
        if is_test_filename(path.name):
            continue
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.ClassDef):
                home[node.name] = path.stem
                bases[node.name] = {ast.unparse(base).rsplit(".", 1)[-1] for base in node.bases}
    found: set[str] = set()
    while new := {name for name in bases if bases[name] & (found | {"BaseProvider"})} - found:
        found |= new
    return {name: home[name] for name in sorted(found)}


_MODULES = _provider_modules()


def _provider_module(stem: str) -> ModuleType:
    """Imported by its full name: ``from .providers import x`` may answer with conftest's package stub."""
    return importlib.import_module(f"llm_shared.providers.{stem}")


def _provider_class(name: str) -> type:
    return getattr(_provider_module(_MODULES[name]), name)


def test_every_provider_is_known_to_send_to_its_base_url_or_to_take_none():
    assert set(_MODULES) == set(_SENDS_TO_SETTING) | _TAKES_NO_ADDRESS


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _MODULES)
async def test_the_judged_address_is_the_called_one(name, monkeypatch):
    provider = _provider_class(name)(settings={"base_url": _INTERNAL, "api_key": "k", "api_token": "k", "model": "m"})

    judged = provider_base_url(provider)

    if name in _TAKES_NO_ADDRESS:
        assert judged is None
    else:
        assert judged == _INTERNAL
        assert (await _SENDS_TO_SETTING[name](provider, monkeypatch)).startswith(_INTERNAL)


@pytest.mark.asyncio
async def test_groq_with_an_internal_base_url_reaches_only_that_host(switch_on, monkeypatch):
    built = _groq_sdk(monkeypatch)
    provider = _provider_class("GroqProvider")(settings={"api_key": "k", "base_url": _INTERNAL})

    await assert_provider_egress_allowed("groq", provider_base_url(provider))
    provider._create_client()

    assert built == [_INTERNAL]


@pytest.mark.asyncio
async def test_huggingface_with_an_internal_base_url_reaches_only_that_host(switch_on, monkeypatch):
    posted = _huggingface_http(monkeypatch)
    provider = _provider_class("HuggingFaceProvider")(settings={"api_token": "k", "base_url": _INTERNAL})

    response = await provider.chat_completion(_request())

    assert response.error is None, response.error
    assert [url for url, _headers in posted] == [f"{_INTERNAL}/v1/chat/completions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["GroqProvider", "HuggingFaceProvider", "VertexAIProvider", "BedrockProvider"])
async def test_a_hosted_provider_with_no_internal_address_is_refused(switch_on, name):
    cls = _provider_class(name)
    # Vertex and Bedrock send to no base_url: an internal one in their settings must not let them through.
    provider = cls(settings={"base_url": _INTERNAL} if name in _TAKES_NO_ADDRESS else {})

    with pytest.raises(EgressBlockedError):
        await assert_provider_egress_allowed(provider.provider_name, provider_base_url(provider))


@pytest.mark.asyncio
async def test_no_system_or_sign_in_token_goes_to_a_callers_huggingface_base_url(monkeypatch):
    huggingface = _provider_module("huggingface")
    monkeypatch.setattr(huggingface, "resolve_provider_key", lambda *_a: "system-token")
    posted = _huggingface_http(monkeypatch)
    provider = huggingface.HuggingFaceProvider(settings={"base_url": _INTERNAL})
    monkeypatch.setattr(BaseProvider, "_signed_in_token", AsyncMock(return_value="sign-in-token"))

    await provider._chat_completion_impl(_request())

    assert "Authorization" not in posted[-1][1]


def _refuse_the_network(monkeypatch) -> list:
    """Every way a provider reaches its host from a health check or a model listing; returns the attempts."""
    attempts: list = []

    def reach(*args, **_kwargs):
        attempts.append(args)
        raise RuntimeError("reached for the network")

    for stem in ("huggingface", "ollama_provider"):
        monkeypatch.setattr(_provider_module(stem), "get_http_client", reach)
    monkeypatch.setattr(_provider_module("bedrock"), "build_boto3_client", reach)
    return attempts


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(set(_MODULES) - {"OpenAICompatibleProvider", "VLLMBaseProvider"}))
async def test_a_refused_provider_is_not_contacted_by_its_health_check_or_model_listing(switch_on, monkeypatch, name):
    attempts = _refuse_the_network(monkeypatch)
    provider = _provider_class(name)(settings={"base_url": "http://public.example.test", "api_key": "k", "model": "m"})
    # The SDK-backed ones reach their host through this client; the others have none.
    monkeypatch.setattr(provider, "_ensure_client", lambda: attempts.append(name), raising=False)
    monkeypatch.setattr(provider, "_ensure_runtime_client", lambda *_a: attempts.append(name), raising=False)

    assert await provider.is_available() is False
    assert isinstance(await provider.list_models(), list)
    assert attempts == []


@pytest.mark.asyncio
async def test_a_provider_on_an_internal_address_is_still_checked_with_the_switch_on(switch_on, monkeypatch):
    checked: list = []
    provider = _provider_class("MistralProvider")(settings={"base_url": _INTERNAL, "api_key": "k"})
    client = MagicMock()
    client.models.list = AsyncMock(side_effect=lambda: checked.append("asked"))
    monkeypatch.setattr(provider, "_ensure_client", lambda: client)

    assert await provider.is_available() is True
    assert checked == ["asked"]
