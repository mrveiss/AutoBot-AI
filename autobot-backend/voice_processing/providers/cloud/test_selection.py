# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for cloud ASR provider selection (Issue #10147)."""

import os
from unittest.mock import patch

import pytest

from voice_processing.providers import selection


@pytest.fixture(autouse=True)
def saved(monkeypatch):
    """The shared settings entry, kept in memory."""
    store: dict[str, str] = {}
    monkeypatch.setattr(selection, "_stored", lambda: store.get("choice"))
    monkeypatch.setattr(selection, "_store", lambda value: store.__setitem__("choice", value))
    return store


def test_env_selected_reads_and_normalizes():
    with patch.dict(os.environ, {"TRANSCRIBER_ASR_PROVIDER": "  Deepgram "}):
        assert selection.get_active_asr_provider_id() == "deepgram"


def test_env_unset_is_none():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("TRANSCRIBER_ASR_PROVIDER", None)
        assert selection.get_active_asr_provider_id() is None


def test_override_beats_env():
    with patch.dict(os.environ, {"TRANSCRIBER_ASR_PROVIDER": "google"}):
        selection.set_active_asr_provider("assemblyai")
        assert selection.get_active_asr_provider_id() == "assemblyai"


def test_an_explicit_none_beats_the_environment_default(saved):
    with patch.dict(os.environ, {"TRANSCRIBER_ASR_PROVIDER": "google"}):
        selection.set_active_asr_provider(None)
        assert selection.get_active_asr_provider_id() is None
    assert saved == {"choice": "none"}


@pytest.mark.parametrize("provider_id", ["tilde", "generic"])
def test_the_other_external_engines_are_chosen_the_same_way(provider_id):
    selection.set_active_asr_provider(provider_id)
    assert selection.get_active_asr_provider_id() == provider_id
    assert selection.get_selected_cloud_provider() is None


def test_set_active_provider_rejects_unknown():
    with pytest.raises(ValueError):
        selection.set_active_asr_provider("not-a-provider")


def test_list_available_reflects_configuration(speech_vault):
    speech_vault("DEEPGRAM_API_KEY", "dg-key")
    providers = {p["id"]: p for p in selection.list_available_providers()}
    assert set(providers) == {"deepgram", "assemblyai", "google", "openai_compatible", "tilde"}
    assert providers["deepgram"]["configured"] is True
    assert providers["assemblyai"]["configured"] is False
    assert providers["deepgram"]["languages"]  # non-empty


def test_get_selected_none_when_unconfigured():
    with patch.dict(os.environ, {"TRANSCRIBER_ASR_PROVIDER": "deepgram"}, clear=False):
        assert selection.get_selected_cloud_provider() is None


def test_get_selected_returns_configured_instance(speech_vault):
    speech_vault("DEEPGRAM_API_KEY", "dg-key")
    with patch.dict(os.environ, {"TRANSCRIBER_ASR_PROVIDER": "deepgram"}):
        provider = selection.get_selected_cloud_provider()
    assert provider is not None
    assert provider.is_configured
