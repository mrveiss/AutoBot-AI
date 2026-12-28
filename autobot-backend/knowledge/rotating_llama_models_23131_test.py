# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge base's openai/anthropic LlamaIndex models follow a rotated vault key (#23131, #22628)."""

import pytest
from llama_index.core import Settings

from knowledge import rotating_llama_models as rlm
from knowledge.base import KnowledgeBaseCore

OLD = "sk-test-old"
NEW = "sk-test-new"


@pytest.fixture
def vault(monkeypatch):
    """The key the vault holds; the test changes ``keys['v']`` to rotate it."""
    keys = {"v": OLD}
    monkeypatch.setattr(rlm, "current_key", lambda env_var, config_attr: keys["v"])
    return keys


def test_openai_llm_rebuilds_clients_on_rotation(vault):
    llm = rlm.new_openai_llm("gpt-4o-mini", 5.0)
    first, afirst = llm._get_client(), llm._get_aclient()
    assert first.api_key == OLD
    assert llm._get_client() is first
    vault["v"] = NEW
    assert llm._get_client().api_key == NEW
    assert llm._get_aclient() is not afirst
    assert llm._get_aclient().api_key == NEW


def test_openai_llm_keeps_client_when_vault_returns_no_key(vault):
    llm = rlm.new_openai_llm("gpt-4o-mini", 5.0)
    client = llm._get_client()
    vault["v"] = ""
    assert llm._get_client() is client


def test_openai_embedding_rebuilds_clients_on_rotation(vault):
    emb = rlm.new_openai_embedding("text-embedding-3-small")
    assert emb._get_client().api_key == OLD
    vault["v"] = NEW
    assert emb._get_client().api_key == NEW
    assert emb._get_aclient().api_key == NEW


def test_anthropic_llm_rebuilds_clients_on_rotation(vault):
    llm = rlm.new_anthropic_llm("claude-sonnet-4-5", 5.0)
    llm._get_all_kwargs()
    first = llm._client
    assert first.api_key == OLD
    llm._get_all_kwargs()
    assert llm._client is first
    vault["v"] = NEW
    llm._get_all_kwargs()
    assert llm._client.api_key == NEW
    assert llm._aclient.api_key == NEW


@pytest.fixture
def restore_settings():
    llm, embed = Settings._llm, Settings._embed_model
    yield
    Settings._llm, Settings._embed_model = llm, embed


@pytest.mark.parametrize("provider", ["ollama", "openai", "anthropic"])
def test_every_accepted_llm_provider_configures(provider, vault, restore_settings):
    KnowledgeBaseCore._configure_llm_provider(None, provider, "m", "http://localhost:1", 5.0, None)
    assert Settings._llm is not None


# OpenAIEmbedding validates the name against its model enum at construction; ollama takes any name.
@pytest.mark.parametrize(("provider", "model"), [("ollama", "m"), ("openai", "text-embedding-3-small")])
def test_every_accepted_embedding_provider_configures(provider, model, vault, restore_settings):
    KnowledgeBaseCore._configure_embedding_provider(None, provider, model, "http://localhost:1", None)
    assert Settings._embed_model is not None


def test_unsupported_providers_are_refused():
    with pytest.raises(ValueError):
        KnowledgeBaseCore._configure_llm_provider(None, "nope", "m", "e", 5.0, None)
    with pytest.raises(ValueError):
        KnowledgeBaseCore._configure_embedding_provider(None, "nope", "m", "e", None)


def test_current_key_reads_the_vault_first_and_follows_its_rotation(monkeypatch):
    """The real wiring, not a stub: the vault's key wins over the SSOT value, and a rotation is seen next call."""
    import services.provider_key_vault as vault_mod

    monkeypatch.setattr(vault_mod, "_vault_state", vault_mod.VAULT_REACHABLE)  # an absent name is really absent
    monkeypatch.setattr(rlm, "_config_key", lambda attr: "sk-ssot")
    monkeypatch.delenv(rlm.OPENAI_KEY_ENV, raising=False)
    monkeypatch.setitem(vault_mod._hydrated_keys, rlm.OPENAI_KEY_ENV, OLD)
    assert rlm.current_key(rlm.OPENAI_KEY_ENV, "openai_api_key") == OLD
    monkeypatch.setitem(vault_mod._hydrated_keys, rlm.OPENAI_KEY_ENV, NEW)
    assert rlm.current_key(rlm.OPENAI_KEY_ENV, "openai_api_key") == NEW
    monkeypatch.delitem(vault_mod._hydrated_keys, rlm.OPENAI_KEY_ENV)
    assert rlm.current_key(rlm.OPENAI_KEY_ENV, "openai_api_key") == "sk-ssot"


def test_anthropic_tokenizer_follows_a_rotation(vault):
    llm = rlm.new_anthropic_llm("claude-haiku-5-5", 5.0)
    assert llm.tokenizer._client.api_key == OLD
    vault["v"] = NEW
    assert llm.tokenizer._client.api_key == NEW
