# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stored key is not a choice: the real registration sends audio only to the chosen provider (#18233).

The registry is built by ``initialize_providers`` from the real provider classes, with keys in the vault.
The saved choice is read at every send, never from a process cache.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import voice_processing.providers as providers
from voice_processing.providers import (
    SpeechProvider,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
    registry_init,
    selection,
)
from voice_processing.providers.cloud import google_provider
from voice_processing.providers.cloud.assemblyai_provider import AssemblyAIProvider
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
from voice_processing.providers.cloud.google_provider import GoogleSpeechProvider
from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.providers.lv.tilde_provider import TildeProvider
from voice_processing.providers.whisper_provider import WhisperProvider
from voice_processing.registry_recognition import RegistryRecognitionEngine

_EXTERNAL = (DeepgramProvider, AssemblyAIProvider, TildeProvider, GenericProvider)


@pytest.fixture()
def sends(monkeypatch, speech_vault) -> dict[type, AsyncMock]:
    """Every external key is stored, no local engine can run, and each external send is recorded."""
    for name in ("DEEPGRAM_API_KEY", "ASSEMBLYAI_API_KEY", "TILDE_API_KEY"):
        speech_vault(name, "stored-key")
    monkeypatch.setattr(selection, "_stored", lambda: None)
    monkeypatch.delenv("TRANSCRIBER_ASR_PROVIDER", raising=False)
    monkeypatch.setattr(WhisperProvider, "is_available", lambda self: False)
    monkeypatch.setattr(GenericProvider, "is_available", lambda self: True)
    recorded = {}
    for cls in _EXTERNAL:
        recorded[cls] = AsyncMock(return_value=[TranscriptSegment("heard", 0.0, 1.0, 0.9)])
        monkeypatch.setattr(cls, "transcribe", recorded[cls])
    return recorded


def _defaults(monkeypatch) -> SpeechProviderRegistry:
    fresh = SpeechProviderRegistry()
    monkeypatch.setattr(providers, "_registry", fresh)
    registry_init.initialize_providers()
    return fresh


def _sent(sends) -> list[type]:
    return [cls for cls, send in sends.items() if send.await_count]


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "lv", "pl"])
async def test_stored_keys_and_no_selection_send_nothing(sends, monkeypatch, language):
    registry = _defaults(monkeypatch)
    with pytest.raises((TranscriptionUnavailableError, ValueError)):
        await registry.transcribe_with_fallback("a.wav", language)
    assert not _sent(sends)


@pytest.mark.asyncio
async def test_a_selection_without_the_language_does_not_promote_another_cloud(sends, monkeypatch):
    """Deepgram has no Polish, so AssemblyAI would be first in that chain: nobody chose it."""
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "deepgram")
    registry = _defaults(monkeypatch)
    with pytest.raises((TranscriptionUnavailableError, ValueError)):
        await registry.transcribe_with_fallback("a.wav", "pl")
    assert not _sent(sends)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choice, language, expected", [("deepgram", "en", DeepgramProvider), ("tilde", "lv", TildeProvider)]
)
async def test_the_chosen_provider_and_no_other_gets_the_audio(sends, monkeypatch, choice, language, expected):
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", choice)
    registry = _defaults(monkeypatch)
    await registry.transcribe_with_fallback("a.wav", language)
    assert _sent(sends) == [expected]


def test_one_chain_reads_the_saved_choice_once(sends, monkeypatch):
    reads: list[int] = []
    monkeypatch.setattr(selection, "_stored", lambda: reads.append(1) or "deepgram")
    registry = _defaults(monkeypatch)
    reads.clear()

    registry.get_all_providers("en")

    assert len(reads) == 1


@pytest.mark.parametrize("choice, expected", [(None, False), ("deepgram", True)])
def test_the_status_agrees_with_the_chain(sends, monkeypatch, choice, expected):
    monkeypatch.setattr(selection, "_stored", lambda: choice)
    _defaults(monkeypatch)
    engine = RegistryRecognitionEngine.__new__(RegistryRecognitionEngine)
    assert engine.can_transcribe_commands() is expected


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


_SERVICE_ACCOUNT = '{"type": "service_account"}'  # pragma: allowlist secret


async def _transcribe_through_the_registry(provider, choice, language, tmp_path):
    audio = tmp_path / "a.wav"
    await asyncio.to_thread(audio.write_bytes, b"RIFF")
    registry = SpeechProviderRegistry()
    registry.register(language, provider, priority=1)
    registry.declare_opt_in(provider, lambda: selection.get_active_asr_provider_id() == choice)
    with pytest.raises(TranscriptionUnavailableError):
        await registry.transcribe_with_fallback(str(audio), language)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cls, choice, language, send",
    [
        (DeepgramProvider, "deepgram", "en", "_call_api"),
        (AssemblyAIProvider, "assemblyai", "en", "_upload"),
        (TildeProvider, "tilde", "lv", "_call_tilde_api"),
    ],
)
async def test_a_choice_withdrawn_while_the_key_is_read_stops_the_send(
    saved, monkeypatch, tmp_path, cls, choice, language, send
):
    provider = cls()  # before the key read below is replaced: Tilde reads its key when built
    saved(choice)
    key = ("stored-key", "") if cls is TildeProvider else "stored-key"
    monkeypatch.setattr(cls, "is_available", lambda self: True)
    monkeypatch.setattr(cls, "_resolve_key", lambda self: saved("none") or key)
    sent = AsyncMock()
    monkeypatch.setattr(cls, send, sent)

    await _transcribe_through_the_registry(provider, choice, language, tmp_path)

    sent.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["the egress check", "the client build"])
async def test_a_choice_withdrawn_during_google_waits_stops_the_send(saved, monkeypatch, tmp_path, during):
    saved("google")
    client = MagicMock()

    async def egress(_url):
        if during == "the egress check":
            saved("none")

    def build(_key):
        if during == "the client build":
            saved("none")
        return client

    monkeypatch.setattr(google_provider, "_google_available", True)
    monkeypatch.setattr(google_provider, "_google_speech", MagicMock())
    monkeypatch.setattr(google_provider, "assert_egress_policy", egress)
    monkeypatch.setattr(GoogleSpeechProvider, "_resolve_key", lambda self: _SERVICE_ACCOUNT)
    monkeypatch.setattr(GoogleSpeechProvider, "_build_client", staticmethod(build))

    await _transcribe_through_the_registry(GoogleSpeechProvider(), "google", "en", tmp_path)

    client.recognize.assert_not_called()


@pytest.mark.asyncio
async def test_a_choice_withdrawn_while_the_audio_loads_stops_the_generic_send(saved, monkeypatch, tmp_path):
    saved("generic")
    provider = GenericProvider()
    engine = MagicMock(transcribe_audio=AsyncMock())

    async def load(_path):
        saved("none")
        return SimpleNamespace(metadata={})

    monkeypatch.setattr(provider, "is_available", lambda: True)
    monkeypatch.setattr(provider, "engine", engine)
    monkeypatch.setattr(provider, "_load_audio_input", load)

    await _transcribe_through_the_registry(provider, "generic", "en", tmp_path)

    engine.transcribe_audio.assert_not_awaited()
