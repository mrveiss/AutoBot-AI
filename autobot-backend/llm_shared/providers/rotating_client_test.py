# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A rotation never leaves a provider pointing at a closed client (#22628)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from llm_shared.providers.groq import GroqProvider
from llm_shared.providers.rotating_client import acquire_client, release_client


class _Client:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _provider(monkeypatch) -> GroqProvider:
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "GROQ_API_KEY", "old-key")
    provider = GroqProvider(settings={})

    def create() -> _Client:
        if not provider._resolve_api_key():
            raise ValueError(provider.missing_key_error)
        return _Client()

    monkeypatch.setattr(provider, "_create_client", create)
    return provider


def test_a_failed_rebuild_leaves_the_old_client_open_and_the_next_call_gets_a_working_one(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    provider = _provider(monkeypatch)
    first = provider._ensure_client()
    monkeypatch.delitem(vault_mod._hydrated_keys, "GROQ_API_KEY")
    monkeypatch.setattr("llm_shared.providers.groq.resolve_provider_key", lambda *a, **k: "")
    with pytest.raises(ValueError):
        provider._ensure_client()
    assert provider._client is first
    assert first.closed is False
    monkeypatch.setattr("llm_shared.providers.groq.resolve_provider_key", lambda *a, **k: "restored-key")
    second = provider._ensure_client()
    assert second is not first
    assert second.closed is False


def test_an_idle_replaced_client_is_closed_at_once(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    provider = _provider(monkeypatch)
    idle = provider._ensure_client()
    monkeypatch.setitem(vault_mod._hydrated_keys, "GROQ_API_KEY", "rotated-key")
    provider._ensure_client()
    assert idle.closed is True


def test_a_client_in_use_survives_any_number_of_rotations_and_closes_on_its_last_release(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    provider = _provider(monkeypatch)
    in_flight = acquire_client(provider, provider._ensure_client())  # a streaming call holds this client
    other = acquire_client(provider, in_flight)  # a second call on the same client
    for key in ("rotated-1", "rotated-2", "rotated-3"):
        monkeypatch.setitem(vault_mod._hydrated_keys, "GROQ_API_KEY", key)
        current = provider._ensure_client()
    assert in_flight.closed is False  # still serving both calls after three rotations
    release_client(provider, in_flight)
    assert in_flight.closed is False  # one call is still using it
    release_client(provider, other)
    assert in_flight.closed is True
    assert current.closed is False


def test_a_release_on_the_failure_path_still_closes_a_retired_client(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    provider = _provider(monkeypatch)
    client = None
    with pytest.raises(RuntimeError):
        try:
            client = acquire_client(provider, provider._ensure_client())
            monkeypatch.setitem(vault_mod._hydrated_keys, "GROQ_API_KEY", "rotated-key")
            provider._ensure_client()
            raise RuntimeError("the call failed")
        finally:
            release_client(provider, client)
    assert client.closed is True


@pytest.mark.asyncio
async def test_a_stream_keeps_its_client_open_until_the_consumer_finishes_or_cancels(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod
    from llm_shared.models import LLMRequest

    provider = _provider(monkeypatch)
    monkeypatch.setattr(provider, "_build_params", lambda request, model: {})

    async def _no_sign_in() -> None:
        return None

    monkeypatch.setattr(provider, "_signed_in_token", _no_sign_in)
    chunk = SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="x"))])

    async def _chunks():
        yield chunk
        yield chunk

    streamed: list[_Client] = []

    async def _create(**_params):
        return _chunks()

    def _create_client() -> _Client:
        client = _Client()
        client.chat = SimpleNamespace(completions=SimpleNamespace(create=_create))
        streamed.append(client)
        return client

    monkeypatch.setattr(provider, "_create_client", _create_client)
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}])
    stream = provider.stream_completion(request)
    assert await stream.__anext__() == "x"  # mid-stream on the first client
    for key in ("rotated-1", "rotated-2"):
        monkeypatch.setitem(vault_mod._hydrated_keys, "GROQ_API_KEY", key)
        provider._ensure_client()
    assert streamed[0].closed is False
    await stream.aclose()  # the consumer cancels
    assert streamed[0].closed is True
