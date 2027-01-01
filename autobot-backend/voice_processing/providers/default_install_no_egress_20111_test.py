# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A default install asks the egress policy for no address with anyone's audio (#20111).

The real registration, with nothing chosen. Every way a provider sends passes the egress policy first: the shared
HTTP client applies it to each request, and the two paths that go through an SDK ask it themselves. Here the
policy records the address and refuses it, so nothing can leave; the contrast case shows that it does record one
once a provider is chosen. ``external_consent_18233_test.py`` covers which provider is chosen.
"""

import pytest

import voice_processing.providers as providers
from autobot_shared import http_client_manager
from autobot_shared.http_egress_guard import EgressBlockedError
from voice_processing import speech_recognition
from voice_processing.providers import (
    CHOOSE_CLOUD_HINT,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
    registry_init,
    selection,
)
from voice_processing.providers.cloud import google_provider
from voice_processing.providers.lv.late_provider import LateProvider
from voice_processing.providers.sphinx_provider import SphinxProvider
from voice_processing.providers.vosk_provider import VoskProvider
from voice_processing.providers.whisper_provider import WhisperProvider

_LOCAL = (WhisperProvider, LateProvider, VoskProvider, SphinxProvider)


@pytest.fixture()
def asked(monkeypatch) -> list[str]:
    """The addresses the egress policy was asked for; each one is refused."""
    addresses: list[str] = []

    async def refuse(url, *_guard):
        addresses.append(url)
        raise EgressBlockedError(f"refused by the test: {url}")

    monkeypatch.setattr(http_client_manager, "apply_egress_guard", refuse)
    monkeypatch.setattr(http_client_manager, "assert_switch_allows", refuse)
    monkeypatch.setattr(speech_recognition, "assert_egress_policy", refuse)
    monkeypatch.setattr(google_provider, "assert_egress_policy", refuse)
    return addresses


@pytest.fixture()
def recording(tmp_path) -> str:
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")
    return str(audio)


def _install(monkeypatch, local_engines: bool) -> SpeechProviderRegistry:
    """The registry as startup builds it, with no provider saved and none in the environment."""
    monkeypatch.setattr(selection, "_stored", lambda: None)
    monkeypatch.delenv("TRANSCRIBER_ASR_PROVIDER", raising=False)
    for cls in _LOCAL:
        monkeypatch.setattr(cls, "is_available", lambda self: local_engines)

    async def heard(self, audio_path, language=None):
        return [TranscriptSegment("heard", 0.0, 1.0, 0.9)]

    for cls in _LOCAL:
        monkeypatch.setattr(cls, "transcribe", heard)
    fresh = SpeechProviderRegistry()
    monkeypatch.setattr(providers, "_registry", fresh)
    registry_init.initialize_providers()
    return fresh


@pytest.mark.asyncio
async def test_a_default_install_transcribes_every_language_without_asking_to_send(asked, recording, monkeypatch):
    registry = _install(monkeypatch, local_engines=True)
    assert registry.languages(), "no language registered: nothing would have been tried"
    for language in registry.languages():
        outcome = await registry.transcribe_with_fallback(recording, language)
        assert not outcome.provider.is_external, language
    assert asked == []


@pytest.mark.asyncio
async def test_with_no_local_engine_the_error_says_so_and_nothing_is_sent(asked, recording, monkeypatch):
    registry = _install(monkeypatch, local_engines=False)
    assert registry.languages(), "no language registered: nothing would have been tried"
    for language in registry.languages():
        with pytest.raises(TranscriptionUnavailableError) as refused:
            await registry.transcribe_with_fallback(recording, language)
        message = str(refused.value)
        assert f"language {language!r}" in message and "unavailable" in message
        assert CHOOSE_CLOUD_HINT in message
    assert asked == []


@pytest.mark.asyncio
async def test_contrast_a_chosen_provider_does_ask_the_egress_policy(asked, recording, speech_vault, monkeypatch):
    speech_vault("DEEPGRAM_API_KEY", "stored-key")
    registry = _install(monkeypatch, local_engines=False)
    monkeypatch.setattr(selection, "_stored", lambda: "deepgram")

    with pytest.raises(TranscriptionUnavailableError):
        await registry.transcribe_with_fallback(recording, "en")

    assert len(asked) == 1 and "deepgram" in asked[0]
