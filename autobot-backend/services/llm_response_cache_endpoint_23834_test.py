# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The response-cache key knows which endpoint and model stand behind a provider's name (#23834).

The providers are real; only ``chat_completion`` is replaced, so what each one says answers a request is its own.
"""

from __future__ import annotations

import socket
import sys
from contextlib import asynccontextmanager
from types import ModuleType
from unittest.mock import DEFAULT, AsyncMock, MagicMock

import pytest

import llm_shared.answer_identity as identity_mod
import llm_shared.provider_oauth_credentials as oauth_mod
import services.llm_response_cache_mixin as mixin_mod
from autobot_shared.content_digest import content_digest
from autobot_shared.endpoint_identity import endpoint_without_credentials
from llm_shared.models import LLMRequest, LLMResponse
from llm_shared.providers.anthropic import AnthropicProvider
from llm_shared.providers.custom_openai import CustomOpenAIProvider
from llm_shared.providers.groq import GroqProvider
from llm_shared.providers.ollama_provider import OllamaProvider
from llm_shared.providers.openai import OpenAIProvider
from llm_shared.providers.vllm_base import VLLMBaseProvider
from llm_shared.run_credentials import llm_principal_scope, watch_answering_credential
from testkit.real_llm_cache import load_real_llm_cache
from testkit.real_llm_service import load_real_llm_service

mod = load_real_llm_service()
cache_mod = load_real_llm_cache()

_MESSAGES = [{"role": "user", "content": "hi"}]
_SECRETS = ("alice-token", "s3cret-pass", "qwerty-key-123")  # pragma: allowlist secret
_SECRET_URL = "https://alice-token:s3cret-pass@llm.internal/v1?api_key=qwerty-key-123"  # pragma: allowlist secret


def _provider(base_url: str, reply: str = "answer", default_model: str = "model-a") -> CustomOpenAIProvider:
    provider = CustomOpenAIProvider(settings={"base_url": base_url, "default_model": default_model, "api_key": "k"})
    response = LLMResponse(content=reply, model=default_model, provider=provider.provider_name)

    async def look_up_the_sign_in_as_the_send_does(_request):
        await oauth_mod.resolve_signed_in_token(provider.provider_name)
        return DEFAULT  # the mock then answers with its return_value

    provider.chat_completion = AsyncMock(return_value=response, side_effect=look_up_the_sign_in_as_the_send_does)
    return provider


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(cache_mod, "get_async_redis_client", AsyncMock(return_value=None))
    monkeypatch.setattr(mixin_mod, "CachedResponse", cache_mod.CachedResponse)
    monkeypatch.setattr(mod, "chat_budget_refusal", AsyncMock(return_value=None))
    registry = MagicMock()
    registry.get_provider_for_request = AsyncMock(side_effect=lambda **_kw: registry.current)
    svc = mod.LLMService(registry=registry)
    svc._response_cache = cache_mod.LLMResponseCache(memory_cache_max_size=20, redis_ttl=60)
    svc._track_usage = AsyncMock()
    return svc


async def _ask(svc, provider) -> str:
    svc._registry.current = provider
    return (await svc.chat(_MESSAGES, temperature=0.0)).content


@pytest.mark.asyncio
async def test_providers_of_one_name_on_different_endpoints_do_not_share_a_reply(service):
    one = _provider("http://one.internal/v1", "from one")
    two = _provider("http://two.internal/v1", "from two")

    assert one.provider_name == two.provider_name
    assert [await _ask(service, one), await _ask(service, two)] == ["from one", "from two"]
    assert await _ask(service, _provider("http://one.internal/v1", "unused")) == "from one"


@pytest.mark.asyncio
async def test_a_new_default_model_is_a_new_key_for_a_request_that_names_no_model(service):
    provider = _provider("http://one.internal/v1", "from model a")
    first = await _ask(service, provider)

    provider.settings["default_model"] = "model-b"
    provider.chat_completion.return_value = LLMResponse(content="from model b", provider=provider.provider_name)

    assert [first, await _ask(service, provider)] == ["from model a", "from model b"]


def test_no_credential_is_part_of_the_key_material(service):
    provider = _provider(_SECRET_URL)
    service._response_cache.generate_cache_key = MagicMock(return_value="k")

    service._response_key(LLMRequest(messages=_MESSAGES), provider)

    keyed = service._response_cache.generate_cache_key.call_args.kwargs
    identity = provider.endpoint_identity()
    assert keyed["options"]["endpoint"] == content_digest(identity)
    assert "llm.internal/v1" in identity
    assert not any(secret in identity or secret in repr(keyed) for secret in _SECRETS)


@pytest.mark.asyncio
async def test_an_endpoint_that_cannot_be_resolved_is_not_shared_and_never_logged(service, monkeypatch):
    log = MagicMock()
    monkeypatch.setattr(identity_mod, "logger", log)
    provider = _provider("http://one.internal/v1")
    monkeypatch.setattr(provider, "_resolve_base_url", MagicMock(side_effect=RuntimeError(_SECRET_URL)))

    await _ask(service, provider)
    await _ask(service, provider)

    assert provider.chat_completion.await_count == 2
    assert service._response_cache.size == 0
    assert log.debug.called
    assert not any(secret in repr(log.mock_calls) for secret in _SECRETS)


def test_accounts_on_one_endpoint_share_an_identity_and_an_unparseable_url_has_none():
    assert endpoint_without_credentials(_SECRET_URL) == endpoint_without_credentials(
        "https://bob:other@llm.internal/v1?api_key=different-456"  # pragma: allowlist secret
    )
    assert endpoint_without_credentials("http://[broken") is None


@pytest.mark.parametrize(
    "provider,request_model,sent",
    [
        (OllamaProvider(settings={"default_model": "local-a"}), None, "local-a"),
        (OllamaProvider(settings={"default_model": "local-a"}), "asked", "asked"),
        (VLLMBaseProvider(settings={"model": "loaded"}), "asked", "loaded"),
    ],
    ids=["ollama_default", "ollama_named", "vllm_ignores_the_name"],
)
def test_a_provider_states_the_model_it_really_sends(provider, request_model, sent):
    assert provider.model_sent_for(LLMRequest(messages=_MESSAGES, model_name=request_model)) == sent


@pytest.mark.parametrize(
    "provider_class,variable", [(OpenAIProvider, "OPENAI_BASE_URL"), (GroqProvider, "GROQ_BASE_URL")]
)
def test_the_sdk_base_url_variable_is_part_of_the_endpoint(monkeypatch, provider_class, variable):
    seen = []
    for host in ("http://one.internal/v1", "http://two.internal/v1"):
        monkeypatch.setenv(variable, host)
        seen.append(provider_class(settings={"api_key": "k"}).endpoint_identity())

    assert seen == ["http://one.internal/v1", "http://two.internal/v1"]


def test_groqs_base_url_setting_is_its_endpoint(monkeypatch):
    monkeypatch.delenv("GROQ_BASE_URL", raising=False)

    provider = GroqProvider(settings={"api_key": "k", "base_url": "http://own.internal"})

    assert provider.endpoint_identity() == "http://own.internal"


@pytest.mark.asyncio
async def test_a_reply_made_with_credentials_given_for_one_run_is_not_shared(service):
    provider = _provider("http://one.internal/v1")
    provider.settings["scoped_credentials"] = True

    await _ask(service, provider)
    await _ask(service, provider)

    assert provider.chat_completion.await_count == 2
    assert service._response_cache.size == 0


def _sign_in_of(monkeypatch, user_id: str) -> None:
    """Sign-in is configured, and only *user_id* holds a token of their own."""
    database = ModuleType("user_management.database")

    @asynccontextmanager
    async def session_context():
        yield MagicMock()

    async def read(_session, _provider_name, subject):
        return {"access_token": "t"} if subject == oauth_mod.user_vault_subject(user_id) else None

    database.db_session_context = session_context
    monkeypatch.setitem(sys.modules, "user_management.database", database)
    monkeypatch.setattr(oauth_mod, "sign_in_configured", lambda _name: True)
    monkeypatch.setattr(oauth_mod, "_read", read)


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id,provider_calls", [("signed-in", 2), ("no-sign-in", 1)])
async def test_a_reply_made_with_a_users_own_sign_in_is_not_shared(service, monkeypatch, user_id, provider_calls):
    _sign_in_of(monkeypatch, "signed-in")
    provider = _provider("http://one.internal/v1")

    with llm_principal_scope(user_id, "org"):
        await _ask(service, provider)
        await _ask(service, provider)

    assert provider.chat_completion.await_count == provider_calls


@pytest.mark.asyncio
async def test_a_default_model_changed_during_the_call_stores_nothing(service):
    provider = _provider("http://one.internal/v1")

    async def change_default_then_answer(_request):
        provider.settings["default_model"] = "model-b"
        return LLMResponse(content="from model b", provider=provider.provider_name)

    provider.chat_completion = AsyncMock(side_effect=change_default_then_answer)
    await _ask(service, provider)

    assert service._response_cache.size == 0


def _system_sign_ins(monkeypatch, orgs: set[str]) -> None:
    """Sign-in is configured; each organisation in *orgs* connected the provider at system scope."""
    _sign_in_of(monkeypatch, "nobody")
    signed_in = {oauth_mod.org_vault_subject(org) for org in orgs}

    async def read(_session, _provider_name, subject):
        return {"access_token": f"token-of-{subject}"} if subject in signed_in else None

    monkeypatch.setattr(oauth_mod, "_read", read)
    monkeypatch.setattr(oauth_mod, "_refresh_strategy", lambda *_a: MagicMock(needs_refresh=lambda _d: False))


async def _ask_as(service, provider, user_id: str, org_id: str) -> None:
    with llm_principal_scope(user_id, org_id):
        await _ask(service, provider)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "signed_in,second_org,provider_calls",
    [({"org-a", "org-b"}, "org-b", 2), ({"org-a"}, "org-b", 2), ({"org-a"}, "org-a", 1), (set(), "org-b", 1)],
    ids=["two_sign_ins", "sign_in_and_api_key", "one_organisation", "api_key_only"],
)
async def test_a_reply_is_shared_only_on_the_same_credential(
    service, monkeypatch, signed_in, second_org, provider_calls
):
    _system_sign_ins(monkeypatch, signed_in)
    provider = _provider("http://one.internal/v1")

    await _ask_as(service, provider, "u1", "org-a")
    await _ask_as(service, provider, "u2", second_org)

    assert provider.chat_completion.await_count == provider_calls


@pytest.mark.asyncio
async def test_the_key_names_the_sign_in_and_never_its_token(service, monkeypatch):
    _system_sign_ins(monkeypatch, {"org-a"})
    keys = MagicMock(return_value="k")
    service._response_cache.generate_cache_key = keys

    await _ask_as(service, _provider("http://one.internal/v1"), "u1", "org-a")

    assert keys.call_args.kwargs["options"]["credential"] == oauth_mod.org_vault_subject("org-a")
    assert "token-of-" not in repr(keys.call_args)


@pytest.mark.asyncio
async def test_without_configured_sign_in_nothing_is_read_and_replies_are_shared(service, monkeypatch):
    _system_sign_ins(monkeypatch, {"org-a"})
    monkeypatch.setattr(oauth_mod, "sign_in_configured", lambda _name: False)
    read = AsyncMock()
    monkeypatch.setattr(oauth_mod, "_read", read)
    provider = _provider("http://one.internal/v1")

    await _ask_as(service, provider, "u1", "org-a")
    await _ask_as(service, provider, "u2", "org-b")

    assert provider.chat_completion.await_count == 1
    read.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_sign_in_lookup_shares_nothing(service, monkeypatch):
    _system_sign_ins(monkeypatch, {"org-a"})
    monkeypatch.setattr(oauth_mod, "_read", AsyncMock(side_effect=RuntimeError("vault down")))
    provider = _provider("http://one.internal/v1")

    await _ask_as(service, provider, "u1", "org-a")
    await _ask_as(service, provider, "u1", "org-a")

    assert provider.chat_completion.await_count == 2
    assert service._response_cache.size == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("resolves_to,walked", [("93.184.216.34", False), ("10.1.2.3", True)], ids=["external", "own"])
async def test_no_sign_in_is_looked_up_for_a_call_the_external_api_switch_refuses(monkeypatch, resolves_to, walked):
    _system_sign_ins(monkeypatch, {"org-a"})
    walk = AsyncMock(return_value=None)
    monkeypatch.setattr(oauth_mod, "first_usable_sign_in", walk)
    monkeypatch.setenv("AUTOBOT_DISABLE_EXTERNAL_APIS", "true")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: [(socket.AF_INET, 0, 0, "", (resolves_to, 0))])

    with llm_principal_scope("u1", "org-a"):
        source = await _provider("http://gateway.example.test/v1").credential_source()

    assert (walk.await_count, source) == ((1, "") if walked else (0, None))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "signed_in,found_by_the_send",
    [({"org-a"}, None), (set(), "org-a")],
    ids=["sign_in_lapses", "sign_in_appears"],
)
async def test_a_reply_made_on_another_credential_than_the_lookup_found_is_not_stored(
    service, monkeypatch, signed_in, found_by_the_send
):
    """The credential changes only while the request is sent; a check before and after would see none of it."""
    _system_sign_ins(monkeypatch, signed_in)
    provider = _provider("http://one.internal/v1")
    send = provider.chat_completion
    found = (oauth_mod.org_vault_subject(found_by_the_send), "t") if found_by_the_send else None

    async def on_the_other_credential(request):
        with monkeypatch.context() as during_the_send:
            during_the_send.setattr(oauth_mod, "first_usable_sign_in", AsyncMock(return_value=found))
            return await send(request)

    provider.chat_completion = on_the_other_credential
    await _ask_as(service, provider, "u1", "org-a")

    send.assert_awaited_once()
    assert service._response_cache.size == 0


@pytest.mark.asyncio
async def test_a_send_that_does_not_say_which_credential_it_used_stores_nothing_where_sign_in_is_possible(
    service, monkeypatch
):
    _system_sign_ins(monkeypatch, set())
    provider = _provider("http://one.internal/v1")
    provider.chat_completion.side_effect = None

    await _ask_as(service, provider, "u1", "org-a")

    provider.chat_completion.assert_awaited_once()
    assert service._response_cache.size == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", [CustomOpenAIProvider, AnthropicProvider])
@pytest.mark.parametrize("org,source", [("org-a", oauth_mod.org_vault_subject("org-a")), ("org-b", "")])
async def test_the_client_a_send_picks_is_on_the_credential_it_notes(monkeypatch, provider_class, org, source):
    _system_sign_ins(monkeypatch, {"org-a"})
    provider = provider_class(settings={"base_url": "http://one.internal/v1", "api_key": "k"})
    sent = watch_answering_credential()

    with llm_principal_scope("u1", org):
        client = await provider._request_client()

    assert sent.sources == {provider.provider_name: source}
    assert ("token-of-" in repr((client.api_key, getattr(client, "auth_token", None)))) == bool(source)
