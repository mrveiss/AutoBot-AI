# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""OpenAI/Anthropic connection status reads the key through the vault resolver, not only YAML (#23412)."""

from __future__ import annotations

import pytest

import services.provider_key_vault as vault_mod
from api.llm import _build_cloud_provider_status
from autobot_shared.ssot_config import config as ssot_config

_HELD = "held-" + "marker"  # built at runtime: not a literal credential


@pytest.fixture(autouse=True)
def _no_other_key_source(monkeypatch):
    monkeypatch.setattr(vault_mod, "_vault_state", vault_mod.VAULT_REACHABLE, raising=False)
    monkeypatch.setattr(ssot_config, "openai_api_key", "", raising=False)
    monkeypatch.setattr(ssot_config, "anthropic_api_key", "", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(vault_mod, "_hydrated_keys", {})


def test_connected_when_only_the_vault_holds_the_key():
    vault_mod._hydrated_keys.update({"OPENAI_API_KEY": _HELD, "ANTHROPIC_API_KEY": _HELD})
    status = _build_cloud_provider_status({"providers": {"openai": {}, "anthropic": {}}})
    assert status["openai"]["status"] == status["anthropic"]["status"] == "connected"
    assert status["openai"]["configured"] and status["anthropic"]["configured"]


def test_disconnected_when_no_source_holds_a_key():
    status = _build_cloud_provider_status({"providers": {}})
    assert status["openai"]["status"] == status["anthropic"]["status"] == "disconnected"


def test_a_yaml_key_still_reports_connected():
    status = _build_cloud_provider_status({"providers": {"openai": {"api_key": _HELD}}})
    assert status["openai"]["status"] == "connected" and status["anthropic"]["status"] == "disconnected"
