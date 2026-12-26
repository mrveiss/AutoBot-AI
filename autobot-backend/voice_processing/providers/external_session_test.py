# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One recording's turns reach one third party at most, and undecided language none at all (#23662, #23663)."""

import pytest

from voice_processing.providers import (
    AUTO_LANGUAGE,
    ExternalSession,
    ProviderUnavailable,
    SpeechProvider,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
)


class _Provider(SpeechProvider):
    supported_languages = ["lv"]

    def __init__(self, name, external=False, error=None, available=True):
        self._name, self.is_external = name, external
        self.error, self.available, self.heard = error, available, []

    @property
    def provider_name(self):
        return self._name

    def is_available(self):
        return self.available

    async def transcribe(self, audio_path, language=None):
        self.heard.append(audio_path)
        if self.error is not None:
            raise self.error
        return [TranscriptSegment(self._name, 0.0, 1.0, 0.9)]


def _registry(*providers, language="lv"):
    """Every external provider in *providers* counts as chosen until its ``chosen`` flag is cleared."""
    registry = SpeechProviderRegistry()
    for provider in providers:
        registry.register(language, provider)
        if provider.is_external:
            provider.chosen = True
            registry.declare_opt_in(provider, lambda p=provider: p.chosen)
    return registry


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [None, RuntimeError("timeout after the upload")])
async def test_changing_the_choice_between_turns_never_adds_a_second_third_party(error):
    first, second, local = _Provider("first", True, error), _Provider("second", True), _Provider("local")
    registry, session = _registry(first, second, local), ExternalSession()
    second.chosen = False
    await registry.transcribe_with_fallback("turn-1", "lv", session)
    first.chosen, second.chosen = False, True

    result = await registry.transcribe_with_fallback("turn-2", "lv", session)

    assert first.heard == ["turn-1"]
    assert second.heard == [], "the audio of one recording reached two third parties"
    assert result.provider is local


@pytest.mark.asyncio
async def test_a_third_party_that_never_ran_does_not_hold_the_session():
    first, second = _Provider("first", True, available=False), _Provider("second", True)
    registry, session = _registry(first, second, _Provider("local")), ExternalSession()
    second.chosen = False
    await registry.transcribe_with_fallback("turn-1", "lv", session)
    first.chosen, second.chosen = False, True

    result = await registry.transcribe_with_fallback("turn-2", "lv", session)

    assert result.provider is second and session.provider is second


@pytest.mark.asyncio
async def test_the_same_third_party_keeps_serving_later_turns():
    chosen = _Provider("chosen", True)
    registry, session = _registry(chosen, _Provider("local")), ExternalSession()
    for turn in ("turn-1", "turn-2"):
        await registry.transcribe_with_fallback(turn, "lv", session)
    assert chosen.heard == ["turn-1", "turn-2"]


@pytest.mark.asyncio
async def test_a_failed_whole_file_leaves_the_turns_open_and_a_failed_turn_ends_them():
    chosen, local = _Provider("chosen", True, RuntimeError("down")), _Provider("local")
    registry, session = _registry(chosen, local), ExternalSession()
    await registry.transcribe_with_fallback("whole", "lv", session)
    session.by_turn = True
    for turn in ("turn-1", "turn-2"):
        assert (await registry.transcribe_with_fallback(turn, "lv", session)).provider is local
    assert chosen.heard == ["whole", "turn-1"]


@pytest.mark.asyncio
async def test_undecided_language_stays_here_even_when_a_third_party_is_chosen():
    chosen, local = _Provider("chosen", True), _Provider("local")
    registry = _registry(chosen, local, language=AUTO_LANGUAGE)
    result = await registry.transcribe_local("turn", "lv")
    assert result.provider is local and chosen.heard == []


@pytest.mark.asyncio
async def test_a_failing_local_engine_is_an_error_not_a_reason_to_send_audio_out():
    chosen, local = _Provider("chosen", True), _Provider("local", error=ProviderUnavailable("no model"))
    registry = _registry(chosen, local, language=AUTO_LANGUAGE)
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await registry.transcribe_local("turn", "lv")
    assert caught.value.reasons == ["local: ProviderUnavailable"]
    assert chosen.heard == []
