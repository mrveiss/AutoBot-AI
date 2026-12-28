# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM registry build skips a refused provider and still registers its siblings (#18094)."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.fixture
def refusing_openai(monkeypatch):
    """OPENAI_API_KEY is held by the vault but unreadable; ANTHROPIC_API_KEY resolves; the rest are unset."""
    import services.provider_key_vault as vault_mod

    def _resolve(name: str, fallback: str = "") -> str:
        if name == "OPENAI_API_KEY":
            raise vault_mod.VaultKeyUnavailableError(name)
        return "anthropic-key" if name == "ANTHROPIC_API_KEY" else ""

    monkeypatch.setattr(vault_mod, "resolve_provider_key", _resolve)


def test_the_refused_provider_is_skipped_and_its_siblings_register(refusing_openai, caplog) -> None:
    from llm_shared import provider_registry

    registry = MagicMock()
    with caplog.at_level(logging.ERROR):
        provider_registry._populate_default_providers(registry)

    registered = [call.args[0].provider_name for call in registry.register.call_args_list]
    assert "anthropic" in registered
    assert "openai" not in registered
    assert "<credential> provider not registered" in caplog.text and "OPENAI_API_KEY" not in caplog.text


_AWS_ENV = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION")


class _KeylessConfig:
    """The real config with every non-key registration gate (endpoint / project URL) unset."""

    _UNSET = {"custom_openai_base_url": "", "vllm_model": "", "vertex_ai_project": ""}

    def __getattr__(self, name: str):
        if name in self._UNSET:
            return self._UNSET[name]
        from autobot_shared.ssot_config import config

        return getattr(config, name)


@pytest.fixture
def keyless_deploy(monkeypatch):
    """No credential from any source bootstrap reads: vault/env keys, endpoint gates, AWS, sign-in (#19290)."""
    import llm_shared.provider_oauth_credentials as oauth
    import services.provider_key_vault as vault_mod
    from llm_shared.providers import bootstrap
    from llm_shared.providers.ollama_provider import OllamaProvider

    monkeypatch.setattr(vault_mod, "resolve_provider_key", lambda name, fallback="": "")
    monkeypatch.setattr(bootstrap, "config", _KeylessConfig())
    monkeypatch.setattr(oauth, "sign_in_configured", lambda name: False)
    for var in _AWS_ENV:
        monkeypatch.delenv(var, raising=False)
    # BedrockProvider's constructor is lazy and never raises, so bootstrap's IAM-role branch registers Bedrock on
    # every keyless host. This patch forces that branch's except path so the test sees the keyless-host provider set
    # (["ollama"]) that #22417 will make real; #22417 owns removing this patch (its third acceptance criterion).
    monkeypatch.setattr(bootstrap, "BedrockProvider", MagicMock(side_effect=RuntimeError("no IAM role")))
    monkeypatch.delenv("AUTOBOT_LLM_PROVIDER_ORDER", raising=False)
    monkeypatch.setattr(OllamaProvider, "is_available", AsyncMock(return_value=True))


@pytest.mark.asyncio
async def test_a_keyless_deploy_registers_only_ollama_and_routes_a_local_model_to_it(
    keyless_deploy, monkeypatch
) -> None:
    from llm_shared import provider_registry
    from llm_shared.models import LLMRequest

    store = MagicMock(needs_reauth=AsyncMock(return_value=False), is_degraded=AsyncMock(return_value=False))
    monkeypatch.setattr(provider_registry, "get_degradation_store", lambda: store)
    monkeypatch.setattr(provider_registry.ProviderRegistry, "_resolve_org_provider", AsyncMock(return_value=None))

    registry = provider_registry.ProviderRegistry()
    provider_registry._populate_default_providers(registry)

    assert [entry["name"] for entry in registry.list_providers()] == ["ollama"]
    request = LLMRequest(messages=[{"role": "user", "content": "summarise"}], model_name="llama3.2:3b")
    chosen = await registry.get_provider_for_request(request=request)
    assert chosen is not None and chosen.provider_name == "ollama"
