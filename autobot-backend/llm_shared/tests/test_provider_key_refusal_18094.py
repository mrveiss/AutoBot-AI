# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM registry build skips a refused provider and still registers its siblings (#18094)."""

from __future__ import annotations

import importlib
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


_AWS_ENV = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_DEFAULT_REGION",
    "AWS_PROFILE",
    "AWS_ROLE_ARN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
)


class _KeylessConfig:
    """The real config with every non-key registration gate (endpoint / project URL) unset."""

    _UNSET = {"custom_openai_base_url": "", "vllm_model": "", "vertex_ai_project": ""}

    def __getattr__(self, name: str):
        if name in self._UNSET:
            return self._UNSET[name]
        from autobot_shared.ssot_config import config

        return getattr(config, name)


@pytest.fixture
def keyless_deploy(monkeypatch, tmp_path):
    """No credential from any source bootstrap reads: vault/env keys, endpoint gates, AWS, sign-in (#19290)."""
    import llm_shared.provider_oauth_credentials as oauth
    import services.provider_key_vault as vault_mod
    from llm_shared.providers.bedrock_credentials import load_credentials_from_vault
    from llm_shared.providers.ollama_provider import OllamaProvider

    bootstrap = importlib.import_module("llm_shared.providers.bootstrap")  # the package stub answers with a mock
    monkeypatch.setattr(vault_mod, "resolve_provider_key", lambda name, fallback="": "")
    monkeypatch.setattr(bootstrap, "config", _KeylessConfig())
    monkeypatch.setattr(oauth, "sign_in_configured", lambda name: False)
    for var in _AWS_ENV:
        monkeypatch.delenv(var, raising=False)
    # The AWS chain finds nothing: no env source (cleared above), no profile or config file, no metadata service.
    for var in ("AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE", "BOTO_CONFIG"):
        monkeypatch.setenv(var, str(tmp_path / "absent"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    vault = MagicMock(list_secrets=MagicMock(return_value=[]))
    monkeypatch.setitem(load_credentials_from_vault.__globals__, "get_secrets_service", lambda: vault)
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
