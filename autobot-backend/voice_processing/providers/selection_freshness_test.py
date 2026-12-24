# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The saved provider choice is read at every send, never from a process cache (#18233)."""

import json
from types import SimpleNamespace

import pytest

from voice_processing.providers import (
    SpeechProvider,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    selection,
)


@pytest.fixture()
def saved(tmp_path, monkeypatch):
    """Write the settings file the choice is read from; the process cache is never consulted."""
    import config

    manager = SimpleNamespace(settings_file=tmp_path / "settings.json", base_config_file=tmp_path / "config.yaml")
    monkeypatch.setattr(config, "config_manager", manager, raising=False)
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "google")

    def write(choice):
        manager.settings_file.write_text(json.dumps({"transcriber": {"asr_provider": choice}}), encoding="utf-8")

    write.file = manager.settings_file
    return write


def test_a_change_saved_by_another_process_is_seen_at_once(saved):
    saved("google")
    assert selection.get_active_asr_provider_id() == "google"
    saved("none")
    assert selection.get_active_asr_provider_id() is None


def test_settings_that_cannot_be_read_mean_nothing_is_chosen_not_the_default(saved):
    saved.file.write_text("{not json", encoding="utf-8")
    assert selection.get_active_asr_provider_id() is None


class _External(SpeechProvider):
    is_external = True

    def __init__(self, before_send):
        self.sent = False
        self._before_send = before_send

    def is_available(self):
        self._before_send()
        return True

    async def transcribe(self, audio_path, language=None):
        self.sent = True
        return []

    @property
    def provider_name(self):
        return "external"

    @property
    def supported_languages(self):
        return ["en"]


@pytest.mark.asyncio
async def test_a_choice_withdrawn_after_the_chain_was_built_stops_the_send(saved):
    saved("google")
    external = _External(before_send=lambda: saved("none"))
    registry = SpeechProviderRegistry()
    registry.register("en", external, priority=1)
    registry.declare_opt_in(external, lambda: selection.get_active_asr_provider_id() == "google")

    with pytest.raises(TranscriptionUnavailableError):
        await registry.transcribe_with_fallback("a.wav", "en")

    assert not external.sent


@pytest.mark.parametrize("character", ["\x7f", "\x92"])
def test_a_character_yaml_refuses_does_not_hide_the_choice(saved, character):
    data = {"ui": {"title": f"a{character}b"}, "transcriber": {"asr_provider": "google"}}
    saved.file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    assert selection.get_active_asr_provider_id() == "google"
