# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No failure of a local engine hands audio to an external provider nobody chose.

Owner ruling of 2026-10-30/31 (#18229, #18233): audio reaches an external provider only when the user chose it.
It replaces the #17781 AC3 exception that #22946 narrowed.
"""

import pytest

from voice_processing.providers import (
    ProviderFailed,
    ProviderUnavailable,
    SpeechProvider,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
)


class _Local(SpeechProvider):
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def transcribe(self, audio_path, language=None):
        raise self._error

    @property
    def provider_name(self):
        return "local"

    @property
    def supported_languages(self):
        return ["en"]


class _External(SpeechProvider):
    is_external = True

    def __init__(self) -> None:
        self.heard_audio = False

    async def transcribe(self, audio_path, language=None):
        self.heard_audio = True
        return [TranscriptSegment("hi", 0.0, 1.0, 0.9, "en")]

    @property
    def provider_name(self):
        return "external"

    @property
    def supported_languages(self):
        return ["en"]


async def _run(error: Exception, *, chosen: bool):
    registry, external = SpeechProviderRegistry(), _External()
    registry.register("en", _Local(error), priority=10)
    registry.register("en", external, priority=1)
    registry.declare_opt_in(external, lambda: chosen)
    try:
        return await registry.transcribe_with_fallback("a.wav", "en"), external
    except TranscriptionUnavailableError as exc:
        return exc, external


_ERRORS = [ProviderFailed("inference died"), ProviderUnavailable("dependency failed to import"), OSError("disk")]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", _ERRORS)
async def test_no_local_failure_hands_audio_to_an_unchosen_external_provider(error):
    """owner ruling of 2026-10-30/31 (#18229, #18233): audio reaches an external provider only when the user chose it."""
    outcome, external = await _run(error, chosen=False)
    assert isinstance(outcome, TranscriptionUnavailableError)
    assert not external.heard_audio
    assert "local" in str(outcome) and "chosen in the transcriber settings" in str(outcome)


@pytest.mark.asyncio
async def test_contrast_a_chosen_external_provider_is_tried_first_and_gets_the_audio():
    outcome, external = await _run(ProviderFailed("inference died"), chosen=True)
    assert external.heard_audio
    assert outcome.provider is external
