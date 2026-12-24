# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM config synchronizer writes through ``config_manager``, not the SSOT proxy (#21570).

The proxy has no ``set_nested()``; the AttributeError was swallowed into a generic
``{"status": "error"}``, so the models list was never saved. Now that the writes take effect, the
synchronizer must not save one agent's model over a global model the agents do not share, a model the
environment overrides, or the empty result of a failed lookup.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

import config as config_pkg
import utils.llm_config_sync as sync_module
from utils.connection_utils import ModelManager

Sync = sync_module.LLMConfigurationSynchronizer
MODEL_ENV = "AUTOBOT_DEFAULT_LLM_MODEL"


def _populate(found: dict) -> tuple[dict, object, list]:
    manager, saved = object(), []
    with (
        # The module's own dict: it wins over the lazy lookup, and nothing is left behind afterwards.
        patch.dict(vars(config_pkg), {"config_manager": manager}),
        patch.object(ModelManager, "get_available_models", AsyncMock(return_value=found)),
        patch.object(sync_module, "set_nested_and_save", lambda *args: saved.append(args)),
    ):
        result = asyncio.run(Sync.ensure_models_populated())
    return result, manager, saved


def test_populating_models_saves_through_the_config_manager():
    found = {"status": "success", "models": [{"name": "model-a"}, "model-b"], "ollama_reachable": True}
    result, manager, saved = _populate(found)
    assert result["status"] == "success"
    assert saved == [(manager, "backend.llm.local.providers.ollama.models", ["model-a", "model-b"])]


def test_a_failed_lookup_leaves_the_saved_list_alone_and_an_empty_one_is_saved():
    result, _, saved = _populate({"status": "success", "models": [], "ollama_reachable": False})
    assert (result["status"], saved) == ("lookup_failed", [])
    result, _, saved = _populate({"status": "success", "models": [], "ollama_reachable": True})
    assert result["status"] == "success"
    assert [args[2] for args in saved] == [[]]


@pytest.mark.parametrize(("fetched", "reachable"), [(None, False), ([], True)])
def test_the_model_listing_tells_a_failed_lookup_from_an_empty_one(fetched, reachable):
    with patch.object(ModelManager, "_fetch_ollama_models", AsyncMock(return_value=fetched)):
        result = asyncio.run(ModelManager.get_available_models())
    assert (result["status"], result["ollama_reachable"]) == ("success", reachable)


class _Ollama:
    """An HTTP client whose one request answers with *status* and *body*, or raises *error*."""

    def __init__(self, status: int = 200, body: dict | None = None, error: Exception | None = None):
        self.status, self._body, self._error = status, body, error

    def tracked_request(self, *_args, **_kwargs):
        return self

    async def __aenter__(self):
        if self._error:
            raise self._error
        return self

    async def __aexit__(self, *_exc):
        return False

    async def json(self) -> dict:
        return self._body


@pytest.mark.parametrize(
    ("client", "expected"),
    [
        (_Ollama(status=503, body={"models": []}), None),
        (_Ollama(error=OSError("connection refused")), None),
        (_Ollama(body={"models": []}), []),
    ],
)
def test_a_failed_ollama_request_is_none_and_an_empty_answer_is_a_list(client, expected):
    with patch("utils.connection_utils.get_http_client", lambda: client):
        assert asyncio.run(ModelManager._fetch_ollama_models()) == expected


class _Manager:
    """Holds a global model and the per-agent models; records what is saved."""

    def __init__(self, agents: dict[str, str]):
        self.model, self.agents, self.saved = "global", agents, []

    def get_llm_config(self) -> dict:
        return {"unified": {"local": {"providers": {"ollama": {"selected_model": self.model}}}}}

    def get_nested(self, path: str, default=None):
        _, agent, key = path.split(".")
        return self.agents[agent] if key == "model" else default

    def update_llm_model(self, model: str) -> None:
        self.saved.append(model)
        self.model = model


def _sync(agents: dict[str, str], model: str = "global") -> tuple[dict, list[str]]:
    import api.agent_config as agent_config

    manager = _Manager(agents)
    manager.model = model
    defaults = {agent: {"default_model": "", "enabled": True} for agent in agents}
    with (
        patch.dict(vars(config_pkg), {"config_manager": manager}),
        patch.object(agent_config, "DEFAULT_AGENT_CONFIGS", defaults),
    ):
        return Sync.sync_llm_config_with_agents(), manager.saved


def test_the_global_model_follows_the_agents_only_when_they_agree(monkeypatch):
    monkeypatch.delenv(MODEL_ENV, raising=False)
    result, saved = _sync({"a": "shared", "b": "shared"})
    assert (result["status"], saved) == ("synchronized", ["shared"])
    result, saved = _sync({"a": "first", "b": "second"})
    assert (result["status"], result["current_model"], saved) == ("agents_differ", "global", [])


def test_a_model_the_environment_overrides_is_not_saved(monkeypatch):
    monkeypatch.setenv(MODEL_ENV, "forced")
    result, saved = _sync({"a": "shared", "b": "shared"})
    assert (result["status"], result["current_model"], saved) == ("env_override", "forced", [])
    monkeypatch.setenv(MODEL_ENV, "shared")
    result, saved = _sync({"a": "shared", "b": "shared"})
    assert (result["status"], saved) == ("synchronized", ["shared"])


def test_no_global_model_is_not_reported_as_synchronized():
    result, saved = _sync({"a": "first", "b": "second"}, model="")
    assert (result["status"], saved) == ("no_global_model", [])


@pytest.mark.parametrize(
    ("sync", "models", "overall"),
    [
        ("synchronized", "success", "success"),
        ("already_synchronized", "success", "success"),
        ("agents_differ", "success", "success"),
        ("env_override", "success", "partial"),
        ("no_global_model", "success", "partial"),
        ("agents_differ", "lookup_failed", "partial"),
        ("env_override", "lookup_failed", "failed"),
    ],
)
def test_the_overall_status_counts_each_outcome(sync, models, overall):
    with (
        patch.object(Sync, "sync_llm_config_with_agents", lambda: {"status": sync}),
        patch.object(Sync, "ensure_models_populated", AsyncMock(return_value={"status": models})),
    ):
        result = asyncio.run(Sync.full_synchronization())
    assert result["overall_status"] == overall
