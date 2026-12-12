# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A raise unlocks the external fallthrough only when it is a dependency failure (#22946, #17781 AC3)."""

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
    is_default_local = True

    def __init__(self, error: Exception, unavailable_after_raising: bool = False) -> None:
        self._error = error
        self._unavailable_after_raising = unavailable_after_raising
        self._raised = False

    def is_available(self) -> bool:
        """False once it has raised, as inside a load-retry window."""
        return not (self._unavailable_after_raising and self._raised)

    async def transcribe(self, audio_path, language=None):
        self._raised = True
        raise self._error

    @property
    def provider_name(self):
        return "local"

    @property
    def supported_languages(self):
        return ["en"]


class _External(SpeechProvider):
    is_external = True
    external_when_local_unavailable = True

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


async def _run(error: Exception, unavailable_after_raising: bool = False):
    registry, external = SpeechProviderRegistry(), _External()
    registry.register("en", _Local(error, unavailable_after_raising), priority=10)
    registry.register("en", external, priority=1)
    try:
        return await registry.transcribe_with_fallback("a.wav", "en"), external
    except TranscriptionUnavailableError as exc:
        return exc, external


@pytest.mark.asyncio
async def test_a_local_inference_failure_never_hands_audio_to_a_non_primary_external_provider():
    outcome, external = await _run(ProviderFailed("inference died"))
    assert isinstance(outcome, TranscriptionUnavailableError)
    assert not external.heard_audio
    assert any("external fallthrough refused" in reason for reason in outcome.reasons)


@pytest.mark.asyncio
async def test_a_dependency_import_failure_falls_back_to_the_unlocked_provider():
    outcome, external = await _run(ProviderUnavailable("dependency failed to import"))
    assert external.heard_audio
    assert outcome.provider is external


@pytest.mark.asyncio
async def test_a_plain_error_from_an_available_provider_stays_raised():
    outcome, external = await _run(OSError("disk"))
    assert isinstance(outcome, TranscriptionUnavailableError)
    assert not external.heard_audio


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ProviderFailed("inference died"), OSError("disk")])
async def test_a_raise_that_leaves_the_provider_in_a_retry_window_is_not_unavailability(error):
    """The regression: reclassifying on ``is_available()`` alone let a real error unlock an external provider."""
    outcome, external = await _run(error, unavailable_after_raising=True)
    assert isinstance(outcome, TranscriptionUnavailableError)
    assert not external.heard_audio
    assert any("external fallthrough refused" in reason for reason in outcome.reasons)
