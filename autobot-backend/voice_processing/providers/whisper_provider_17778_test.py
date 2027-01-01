# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Provider choice and fallback order (#17778).

Assertions are about WHICH provider is chosen, never about transcript text.
"""

from unittest.mock import AsyncMock, create_autospec, patch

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
from voice_processing.providers.generic_provider import GENERIC_LANGUAGES, GenericProvider
from voice_processing.providers.whisper_provider import WhisperProvider


def _seg(text: str = "x") -> TranscriptSegment:
    return TranscriptSegment(text=text, start_time=0.0, end_time=0.0, confidence=0.9)


def _fake(name: str, segments=None, *, available=True, error=None):
    provider = create_autospec(SpeechProvider, instance=True, spec_set=True)
    type(provider).provider_name = name
    provider.is_available.return_value = available
    provider.is_external = False
    if error is not None:
        provider.transcribe.side_effect = error
    else:
        provider.transcribe.return_value = segments if segments is not None else [_seg()]
    return provider


def _registry_with_defaults(monkeypatch, *, cloud_key: bool):
    """The registry exactly as ``initialize_providers`` builds it."""
    import voice_processing.providers as providers_pkg
    import voice_processing.providers.registry_init as registry_init
    from voice_processing.providers import selection

    fresh = SpeechProviderRegistry()
    monkeypatch.setattr(providers_pkg, "_registry", fresh)
    if not cloud_key:
        monkeypatch.setattr(selection, "_PROVIDER_MAP", {})
    registry_init.initialize_providers()
    return fresh


def test_english_without_cloud_key_chooses_whisper(monkeypatch):
    registry = _registry_with_defaults(monkeypatch, cloud_key=False)
    assert isinstance(registry.get_provider("en"), WhisperProvider)


@pytest.mark.parametrize("lang", GENERIC_LANGUAGES)
def test_whisper_sits_between_cloud_and_generic_for_every_generic_language(monkeypatch, lang):
    registry = _registry_with_defaults(monkeypatch, cloud_key=False)
    names = [type(p).__name__ for p in registry.get_all_providers(lang)]
    assert names == ["WhisperProvider"]


def test_latvian_keeps_late_then_tilde_first(monkeypatch):
    registry = _registry_with_defaults(monkeypatch, cloud_key=False)
    for lang in ("lv", "lat"):
        names = [type(p).__name__ for p in registry.get_all_providers(lang)]
        assert names == ["LateProvider", "WhisperProvider"]  # Tilde and Generic are external and unchosen (#18233)


def test_cloud_provider_beats_whisper_for_english(monkeypatch):
    registry = _registry_with_defaults(monkeypatch, cloud_key=False)
    cloud = _fake("cloud")
    registry.register("en", cloud, priority=15)
    assert registry.get_provider("en") is cloud


@pytest.mark.asyncio
async def test_failing_top_provider_falls_through_to_the_next():
    registry = SpeechProviderRegistry()
    top = _fake("top", error=RuntimeError("boom"))
    second = _fake("second")
    registry.register("en", top, priority=10)
    registry.register("en", second, priority=0)
    outcome = await registry.transcribe_with_fallback("a.wav", "en")
    assert outcome.provider is second
    top.transcribe.assert_awaited_once()


@pytest.mark.asyncio
async def test_unavailable_provider_is_skipped_to_the_next_local_one():
    registry = SpeechProviderRegistry()
    unavailable = _fake("down", available=False)
    last = _fake("last")
    registry.register("en", unavailable, priority=10)
    registry.register("en", last, priority=0)
    outcome = await registry.transcribe_with_fallback("a.wav", "en")
    assert outcome.provider is last
    unavailable.transcribe.assert_not_called()


@pytest.mark.asyncio
async def test_empty_result_ends_the_chain_and_never_reaches_a_second_provider():
    registry = SpeechProviderRegistry()
    empty = _fake("empty", segments=[])
    later = _fake("later")
    registry.register("en", empty, priority=10)
    registry.register("en", later, priority=0)
    outcome = await registry.transcribe_with_fallback("a.wav", "en")
    assert outcome.provider is empty and outcome.segments == []
    later.transcribe.assert_not_called()


def _external(name, **kwargs):
    provider = _fake(name, **kwargs)
    provider.is_external = True
    return provider


def _chain_of(language, *entries, chosen=()):
    """A registry holding *entries* ``(provider, priority)``; the user has chosen the providers in *chosen*."""
    registry = SpeechProviderRegistry()
    for provider, priority in entries:
        registry.register(language, provider, priority=priority)
        if provider.is_external:
            registry.declare_opt_in(provider, lambda picked=provider in chosen: picked)
    return registry


@pytest.mark.asyncio
async def test_a_failed_chosen_cloud_goes_local_and_never_to_another_external_provider():
    """owner ruling of 2026-10-30/31 (#18229, #18233): audio reaches an external provider only when the user chose it."""
    selected, other = _external("selected", error=RuntimeError("down")), _external("other")
    whisper = _fake("whisper")
    registry = _chain_of("en", (selected, 20), (other, 15), (whisper, 5), chosen=[selected])
    outcome = await registry.transcribe_with_fallback("a.wav", "en")
    assert outcome.provider is whisper
    other.transcribe.assert_not_called()


@pytest.mark.asyncio
async def test_two_chosen_external_providers_never_both_receive_one_call():
    """owner ruling of 2026-10-30/31 (#18229, #18233): audio reaches an external provider only when the user chose it."""
    selected, other = _external("selected", error=RuntimeError("down")), _external("other")
    registry = _chain_of("en", (selected, 20), (other, 15), chosen=[selected, other])
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await registry.transcribe_with_fallback("a.wav", "en")
    assert "other: external fallthrough refused" in caught.value.reasons
    other.transcribe.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "lv"])
async def test_with_nothing_chosen_and_no_local_engine_the_error_names_it_and_the_setting(language):
    """owner ruling of 2026-10-30/31 (#18229, #18233): audio reaches an external provider only when the user chose it. It replaces the Generic (#17781 AC3) and Tilde (#17778) exceptions."""
    external = _external("tilde")
    registry = _chain_of(language, (_fake("localengine", available=False), 10), (external, 5))
    with pytest.raises(TranscriptionUnavailableError, match="chosen in the transcriber settings") as caught:
        await registry.transcribe_with_fallback("a.wav", language)
    assert caught.value.reasons == ["localengine: unavailable"]
    external.transcribe.assert_not_called()


@pytest.mark.asyncio
async def test_a_language_with_only_unchosen_external_providers_is_unavailable_not_unknown():
    registry = _chain_of("lv", (_external("tilde"), 5))
    with pytest.raises(TranscriptionUnavailableError, match="no local speech engine"):
        await registry.transcribe_with_fallback("a.wav", "lv")


@pytest.mark.asyncio
async def test_whisper_unavailable_does_not_send_audio_to_generic(monkeypatch):
    """Owner rulings of 2026-10-30/31 on #18229 replace #17781 AC3: no automatic external fallback.

    Uses the REAL ``GenericProvider`` as ``registry_init`` registers it, not a stand-in (#18272).
    """
    registry = _registry_with_defaults(monkeypatch, cloud_key=False)
    with (
        patch("voice_processing.providers.whisper_provider.whisper_loadable", return_value=False),
        patch.object(GenericProvider, "is_available", return_value=True),
        patch.object(GenericProvider, "transcribe", new=AsyncMock()) as run,
    ):
        with pytest.raises(TranscriptionUnavailableError):
            await registry.transcribe_with_fallback("a.wav", "en")
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_provider_raises_and_all_raising_is_a_failure_with_reasons():
    registry = SpeechProviderRegistry()
    with pytest.raises(ValueError, match="No speech provider"):
        await registry.transcribe_with_fallback("a.wav", "xx")
    registry.register("en", _fake("a", error=RuntimeError("first")), priority=1)
    registry.register("en", _fake("b", error=RuntimeError("last")), priority=0)
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await registry.transcribe_with_fallback("a.wav", "en")
    assert caught.value.reasons == ["a: RuntimeError", "b: RuntimeError"]


@pytest.mark.asyncio
async def test_a_provider_that_ran_with_no_speech_is_a_genuine_empty_not_an_error():
    registry = SpeechProviderRegistry()
    registry.register("en", _fake("a", segments=[]), priority=0)
    outcome = await registry.transcribe_with_fallback("a.wav", "en")
    assert outcome.provider is not None and outcome.segments == []


# ── startup registration (#23504) ──


@pytest.fixture()
def fresh(monkeypatch) -> SpeechProviderRegistry:
    registry = SpeechProviderRegistry()
    monkeypatch.setattr(providers, "_registry", registry)
    return registry


def _chains(registry) -> dict[str, list[str]]:
    return {code: [type(p).__name__ for p in registry.get_all_providers(code)] for code in registry.languages()}


def test_a_call_that_fails_part_way_leaves_nothing_and_the_retry_lists_each_provider_once(fresh, monkeypatch):
    monkeypatch.setattr(selection, "_PROVIDER_MAP", {})
    real, calls = registry_init.GenericProvider, []

    def raise_once():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("not ready")
        return real()

    monkeypatch.setattr(registry_init, "GenericProvider", raise_once)

    with pytest.raises(RuntimeError):
        registry_init.initialize_providers()
    assert not any(_chains(fresh).values()) and not fresh.defaults_registered

    registry_init.initialize_providers()

    chains = _chains(fresh)
    assert chains["en"] and all(len(chain) == len(set(chain)) for chain in chains.values())


class _Cloud(SpeechProvider):
    is_external = True
    is_configured = True
    name = "cloud"

    async def transcribe(self, audio_path, language=None):
        raise AssertionError(f"audio reached {self.name}")

    @property
    def provider_name(self) -> str:
        return self.name

    @property
    def supported_languages(self):
        return ["en", "lv"]


class _First(_Cloud):
    name = "first"


class _Second(_Cloud):
    name = "second"


@pytest.mark.parametrize("chosen", [None, "second"])
def test_only_the_selected_cloud_joins_a_chain_and_leads_it(monkeypatch, chosen):
    """owner ruling of 2026-10-30/31 (#18229, #18233): a configured key is not a choice."""
    from voice_processing.providers import selection

    monkeypatch.setattr(selection, "_PROVIDER_MAP", {"first": _First, "second": _Second})
    monkeypatch.setattr(selection, "_stored", lambda: chosen)
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "none")  # recognition configured, on this server (#24187)
    registry = _registry_with_defaults(monkeypatch, cloud_key=True)

    chains = {code: [type(p).__name__ for p in registry.get_all_providers(code)] for code in ("en", "lv")}

    assert all(("_Second" in chain) == (chosen == "second") and "_First" not in chain for chain in chains.values())
    assert chains["en"][0] == ("_Second" if chosen else "WhisperProvider")
    assert chains["lv"][0] == ("_Second" if chosen else "LateProvider")


@pytest.mark.asyncio
async def test_latvian_without_late_is_transcribed_by_local_whisper_and_no_external(monkeypatch):
    from voice_processing.providers import selection

    monkeypatch.setattr(selection, "_PROVIDER_MAP", {})
    monkeypatch.setattr(selection, "_stored", lambda: None)
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "none")  # recognition configured, on this server (#24187)
    registry = _registry_with_defaults(monkeypatch, cloud_key=False)
    late = registry.get_all_providers("lv")[0]
    monkeypatch.setattr(late, "is_available", lambda: False)
    monkeypatch.setattr(WhisperProvider, "is_available", lambda self: True)
    monkeypatch.setattr(WhisperProvider, "transcribe", AsyncMock(return_value=[_seg("sveiki")]))
    outcome = await registry.transcribe_with_fallback("a.wav", "lv")
    assert isinstance(outcome.provider, WhisperProvider)
    assert [p.is_external for p in registry.get_all_providers("lv")] == [False, False]
