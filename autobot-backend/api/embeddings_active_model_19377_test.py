# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""/api/embeddings reports the model actually in use and no longer fakes a model change (#19377)."""

from __future__ import annotations

import json

import pytest

import api.embeddings as emb
from api.schemas_knowledge import EmbeddingUpdate
from autobot_shared.ssot_config import get_config


def _body(response) -> dict:
    return json.loads(response.body)


@pytest.mark.asyncio
async def test_put_refuses_and_names_the_switch(monkeypatch):
    monkeypatch.setattr(emb, "active_embedding_model", lambda: "nomic-embed-text:latest")
    writes = []
    monkeypatch.setattr(emb.config_manager, "set_nested", lambda *a: writes.append(a))

    response = await emb.update_embedding_settings.__wrapped__(
        EmbeddingUpdate(provider="ollama", selected_model="mxbai-embed-large:latest"), admin_check=True
    )

    assert response.status_code == 409
    assert "'nomic-embed-text:latest'" in _body(response)["message"] and "#19379" in _body(response)["message"]
    assert writes == [], "nothing is written"


@pytest.mark.asyncio
async def test_settings_and_status_report_the_resolver_model(monkeypatch):
    monkeypatch.setattr(emb, "active_embedding_model", lambda: "mxbai-embed-large:latest")
    file_copy = {"provider": "ollama", "providers": {"ollama": {"selected_model": "phi3:mini", "endpoint": "e"}}}
    monkeypatch.setattr(emb.config_manager, "get_nested", lambda *a, **k: json.loads(json.dumps(file_copy)))

    settings = _body(await emb.get_embedding_settings.__wrapped__(current_user={}))
    status = _body(await emb.get_embedding_status.__wrapped__(current_user={}))

    assert settings["embedding_config"]["providers"]["ollama"]["selected_model"] == "mxbai-embed-large:latest"
    assert status["embedding_status"]["model"] == "mxbai-embed-large:latest"


@pytest.mark.asyncio
async def test_settings_and_status_name_the_same_provider_when_nothing_is_configured(monkeypatch):
    monkeypatch.setattr(emb, "active_embedding_model", lambda: "text-embedding-3-small")
    monkeypatch.setattr(emb.config_manager, "get_nested", lambda *a, **k: {})
    monkeypatch.setattr(get_config().llm, "llamaindex_embedding_provider", "openai")

    settings = _body(await emb.get_embedding_settings.__wrapped__(current_user={}))["embedding_config"]
    status = _body(await emb.get_embedding_status.__wrapped__(current_user={}))["embedding_status"]

    assert settings["provider"] == status["provider"] == "openai"
    assert settings["providers"]["openai"]["selected_model"] == "text-embedding-3-small"
