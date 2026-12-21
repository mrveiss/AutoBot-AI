# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Ollama origins chat posts to pass ``EGRESS_POLICY``; an unrelated private origin still does not (#23502)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared import egress_allowlist as al
from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.ssot_config import config
from chat_workflow import ollama_egress_origins as mod

pytestmark = pytest.mark.asyncio

GPU = "http://10.0.0.5:11434"
CONFIGURED = "http://10.0.0.6:11434"
UNRELATED = "http://10.0.0.9:11434"


@pytest.fixture(autouse=True)
def _providers(monkeypatch):
    al.reset_internal_origin_state()
    al.register_internal_origin_provider(mod._ollama_origins)
    yield
    al.reset_internal_origin_state()


def _config_manager(monkeypatch, **ollama_cfg):
    manager = SimpleNamespace(
        get_nested=lambda path, default=None: ollama_cfg if path == "backend.llm.ollama" else default
    )
    monkeypatch.setattr(mod, "provide_config_manager", lambda: manager)


def _no_slm(monkeypatch):
    monkeypatch.setattr("services.slm_client._discovery_cache.get", lambda name: None)


async def test_the_ssot_gpu_endpoint_is_a_static_internal_origin(monkeypatch):
    _config_manager(monkeypatch)
    _no_slm(monkeypatch)
    with patch.object(config.llm, "ollama_gpu_endpoint", GPU):
        assert "http://10.0.0.5:11434" in al.static_internal_origins()
        await assert_egress_policy(GPU + "/api/generate")


async def test_a_config_gpu_endpoint_with_a_gpu_model_is_admitted(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED, gpu_endpoint=GPU, gpu_models=["qwen3.5:9b"])
    _no_slm(monkeypatch)
    await assert_egress_policy(GPU + "/api/generate")


async def test_the_config_manager_endpoint_is_admitted(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED + "/api/generate")
    _no_slm(monkeypatch)
    await assert_egress_policy(CONFIGURED + "/api/generate")


async def test_an_slm_discovered_host_is_admitted_from_the_cache_alone(monkeypatch):
    _config_manager(monkeypatch)
    monkeypatch.setattr("services.slm_client._discovery_cache.get", lambda name: "http://10.0.0.7:11434")
    await assert_egress_policy("http://10.0.0.7:11434/api/generate")


async def test_an_unrelated_private_origin_is_still_refused(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED, gpu_endpoint=GPU)
    _no_slm(monkeypatch)
    with pytest.raises(EgressBlockedError):
        await assert_egress_policy(UNRELATED + "/api/generate")


async def test_a_badly_shaped_config_url_is_not_trusted(monkeypatch):
    _config_manager(monkeypatch, endpoint="http://10.0.0.6:11434@evil.example:80/")
    _no_slm(monkeypatch)
    assert await mod._ollama_origins() == []


async def test_discovery_invalidates_the_origin_cache(monkeypatch):
    discover = AsyncMock(return_value="http://10.0.0.7:11434")
    monkeypatch.setattr("services.slm_client.discover_service", discover)
    with patch.object(mod, "invalidate_internal_origin_cache") as invalidate:
        assert await mod.discover_ollama_url() == "http://10.0.0.7:11434"
    discover.assert_awaited_once_with("ollama")
    invalidate.assert_called_once_with()
