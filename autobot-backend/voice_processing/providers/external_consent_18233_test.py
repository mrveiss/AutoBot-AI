# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stored key is not a choice: the real registration sends audio only to the chosen provider (#18233).

The registry is built by ``initialize_providers`` from the real provider classes, with keys in the vault.
"""

from unittest.mock import AsyncMock

import pytest

import voice_processing.providers as providers
from voice_processing.providers import (
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
    registry_init,
    selection,
)
from voice_processing.providers.cloud.assemblyai_provider import AssemblyAIProvider
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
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
    monkeypatch.delenv("AUTOBOT_SPEECH_EXTERNAL_FALLTHROUGH", raising=False)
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


@pytest.mark.asyncio
async def test_the_opt_in_still_lets_an_unchosen_provider_run(sends, monkeypatch):
    monkeypatch.setenv("AUTOBOT_SPEECH_EXTERNAL_FALLTHROUGH", "true")
    registry = _defaults(monkeypatch)
    await registry.transcribe_with_fallback("a.wav", "pl")
    assert _sent(sends) == [AssemblyAIProvider]


@pytest.mark.parametrize(
    "choice, opt_in, expected", [(None, "false", False), ("deepgram", "false", True), (None, "true", True)]
)
def test_the_status_agrees_with_the_chain(sends, monkeypatch, choice, opt_in, expected):
    monkeypatch.setattr(selection, "_stored", lambda: choice)
    monkeypatch.setenv("AUTOBOT_SPEECH_EXTERNAL_FALLTHROUGH", opt_in)
    _defaults(monkeypatch)
    engine = RegistryRecognitionEngine.__new__(RegistryRecognitionEngine)
    assert engine.can_transcribe_commands() is expected
