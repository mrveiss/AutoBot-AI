# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Vosk and Sphinx are registry providers when this host has them, below Whisper (#23689)."""

import pytest

import config
from voice_processing import providers
from voice_processing.providers import SpeechProviderRegistry, registry_init, selection
from voice_processing.providers.sphinx_provider import SphinxProvider
from voice_processing.providers.vosk_provider import VoskProvider


def _chain(monkeypatch, language: str, *, available: bool = True, voice: dict | None = None) -> list[str]:
    fresh = SpeechProviderRegistry()
    monkeypatch.setattr(providers, "_registry", fresh)
    monkeypatch.setattr(selection, "_PROVIDER_MAP", {})
    monkeypatch.setattr(selection, "_stored", lambda: "none")
    monkeypatch.setattr(config, "get_config_section", lambda _section: voice or {})
    for engine in (VoskProvider, SphinxProvider):
        monkeypatch.setattr(engine, "is_available", lambda _self: available)
    registry_init.initialize_providers()
    return [type(p).__name__ for p in fresh.get_all_providers(language)]


def test_the_reserve_engines_come_after_whisper(monkeypatch):
    assert _chain(monkeypatch, "en") == ["WhisperProvider", "VoskProvider", "SphinxProvider"]


def test_contrast_an_engine_this_host_lacks_is_not_registered(monkeypatch):
    assert _chain(monkeypatch, "en", available=False) == ["WhisperProvider"]


def test_vosk_serves_the_language_of_its_model(monkeypatch):
    assert _chain(monkeypatch, "lv", voice={"stt_language": "lv-LV"}) == [
        "LateProvider",
        "WhisperProvider",
        "VoskProvider",
    ]


def test_the_vosk_preference_still_puts_vosk_ahead_of_whisper(monkeypatch):
    chain = _chain(monkeypatch, "en", voice={"preferred_stt": "vosk"})
    assert chain == ["VoskProvider", "WhisperProvider", "SphinxProvider"]


@pytest.mark.parametrize("provider_id", ["generic", "tilde"])
def test_the_settings_screen_offers_every_external_engine_that_needs_no_cloud_class(monkeypatch, provider_id):
    monkeypatch.setattr(selection, "_PROVIDER_MAP", {})
    assert provider_id in {entry["id"] for entry in selection.list_available_providers()}
