# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Realtime seam providers resolve their credential through the System vault, never os.environ (#23169)."""

from unittest.mock import patch

import pytest

import services.provider_key_vault as vault
from voice_processing.realtime import seam
from voice_processing.realtime.seam import ElevenLabsConversationalProvider, GeminiLiveProvider, UltravoxProvider

SEAMS = [GeminiLiveProvider, ElevenLabsConversationalProvider, UltravoxProvider]


@pytest.fixture
def reachable_vault(monkeypatch):
    """A hydrated, reachable vault holding nothing; tests add the keys they need."""
    monkeypatch.setattr(vault, "_vault_state", vault.VAULT_REACHABLE)
    monkeypatch.setattr(vault, "_hydrated_keys", {})
    monkeypatch.setattr(vault, "_unreadable_keys", set())
    return vault._hydrated_keys


@pytest.mark.parametrize("provider_cls", SEAMS)
def test_a_credential_held_only_in_the_vault_marks_the_provider_configured(provider_cls, reachable_vault, monkeypatch):
    monkeypatch.delenv(provider_cls._credential_env, raising=False)
    reachable_vault[provider_cls._credential_env] = "vault-only-value"
    assert provider_cls().is_configured is True


@pytest.mark.parametrize("provider_cls", SEAMS)
def test_a_credential_only_in_the_environment_does_not(provider_cls, reachable_vault, monkeypatch):
    monkeypatch.setenv(provider_cls._credential_env, "env-only-value")
    assert provider_cls().is_configured is False


@pytest.mark.parametrize("provider_cls", SEAMS)
def test_the_credential_name_is_hydrated_from_the_vault(provider_cls):
    """Hydration reads only registered names, so an unregistered one is never found in the vault."""
    assert provider_cls._credential_env in vault.VAULT_RESOLVED_CREDENTIAL_NAMES


def test_an_unreadable_vault_reports_unconfigured_and_does_not_raise(reachable_vault, monkeypatch):
    monkeypatch.setattr(vault, "_unreadable_keys", {GeminiLiveProvider._credential_env})
    with patch.object(seam, "logger") as logger:
        assert GeminiLiveProvider().is_configured is False
    logger.error.assert_called_once()
