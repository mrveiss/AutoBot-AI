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
    monkeypatch.setattr(mod, "_discovered_origin", None)
    al.register_internal_origin_provider(mod._ollama_origins)
    yield
    al.reset_internal_origin_state()


def _config_manager(monkeypatch, **ollama_cfg):
    manager = SimpleNamespace(
        get_nested=lambda path, default=None: ollama_cfg if path == "backend.llm.ollama" else default
    )
    monkeypatch.setattr(mod, "provide_config_manager", lambda: manager)


async def test_the_ssot_gpu_endpoint_is_a_static_internal_origin(monkeypatch):
    _config_manager(monkeypatch)
    with patch.object(config.llm, "ollama_gpu_endpoint", GPU):
        assert "http://10.0.0.5:11434" in al.static_internal_origins()
        await assert_egress_policy(GPU + "/api/generate")


async def test_a_config_gpu_endpoint_with_a_gpu_model_is_admitted(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED, gpu_endpoint=GPU, gpu_models=["qwen3.5:9b"])
    await assert_egress_policy(GPU + "/api/generate")


async def test_the_config_manager_endpoint_is_admitted(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED + "/api/generate")
    await assert_egress_policy(CONFIGURED + "/api/generate")


async def test_a_discovered_host_is_admitted_whichever_source_answered(monkeypatch):
    _config_manager(monkeypatch)
    monkeypatch.setattr("services.slm_client.discover_service", AsyncMock(return_value="http://10.0.0.7:11434"))
    await mod.discover_ollama_url()
    await assert_egress_policy("http://10.0.0.7:11434/api/generate")


async def test_an_unrelated_private_origin_is_still_refused(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED, gpu_endpoint=GPU)
    with pytest.raises(EgressBlockedError):
        await assert_egress_policy(UNRELATED + "/api/generate")


async def test_a_badly_shaped_config_url_is_not_trusted(monkeypatch):
    _config_manager(monkeypatch, endpoint="http://10.0.0.6:11434@evil.example:80/")
    assert "http://10.0.0.6:11434" not in await mod._ollama_origins()
    assert "http://evil.example:80" not in await mod._ollama_origins()


async def test_a_repeat_discovery_of_the_same_url_does_not_invalidate_a_changed_one_does(monkeypatch):
    discover = AsyncMock(return_value="http://10.0.0.7:11434")
    monkeypatch.setattr("services.slm_client.discover_service", discover)
    with patch.object(mod, "invalidate_internal_origin_cache") as invalidate:
        assert await mod.discover_ollama_url() == "http://10.0.0.7:11434"
        invalidate.assert_called_once_with()
        await mod.discover_ollama_url()
        invalidate.assert_called_once_with()  # same origin: the cache is kept
        discover.return_value = "http://10.0.0.8:11434"
        await mod.discover_ollama_url()
        assert invalidate.call_count == 2
    discover.assert_awaited_with("ollama")


async def test_a_raising_config_manager_keeps_the_discovered_origin(monkeypatch, caplog):
    def broken():
        raise RuntimeError("config down")

    monkeypatch.setattr(mod, "provide_config_manager", broken)
    monkeypatch.setattr("services.slm_client.discover_service", AsyncMock(return_value="http://10.0.0.7:11434"))
    await mod.discover_ollama_url()
    with caplog.at_level("WARNING"):
        assert await mod._ollama_origins() == ["http://10.0.0.7:11434"]
    assert "config unreadable" in caplog.text


async def test_a_wildcard_bind_endpoint_is_trusted_as_the_loopback_the_request_goes_to(monkeypatch):
    _config_manager(monkeypatch, endpoint="http://0.0.0.0:11434", gpu_endpoint="http://0.0.0.0:11435")
    await assert_egress_policy("http://127.0.0.1:11434/api/generate")
    await assert_egress_policy("http://127.0.0.1:11435/api/generate")


async def test_a_wildcard_bind_discovered_url_is_trusted_as_loopback(monkeypatch):
    _config_manager(monkeypatch)
    monkeypatch.setattr("services.slm_client.discover_service", AsyncMock(return_value="http://0.0.0.0:11436"))
    await mod.discover_ollama_url()
    await assert_egress_policy("http://127.0.0.1:11436/api/generate")
