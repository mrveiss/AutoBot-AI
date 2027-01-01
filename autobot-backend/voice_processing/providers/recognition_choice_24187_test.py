# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: nothing recognises speech until someone chose, and this server and a provider never replace each other."""

import io
import threading
from unittest.mock import AsyncMock

import pytest

from voice_processing.providers import (
    SpeechProvider,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
    selection,
)


class _Engine(SpeechProvider):
    def __init__(self, name: str, external: bool, fails: bool = False):
        self._name, self.is_external = name, external
        self.transcribe = AsyncMock(
            side_effect=RuntimeError("down") if fails else None, return_value=[TranscriptSegment("hi", 0, 1, 0.9)]
        )

    @property
    def provider_name(self) -> str:
        return self._name

    @property
    def supported_languages(self):
        return ["en"]

    def is_available(self) -> bool:
        return True

    async def transcribe(self, audio_path, language):  # replaced per instance
        raise NotImplementedError


def _registry(choice, *, local_fails=False, cloud_fails=False):
    local, cloud = _Engine("local", False, local_fails), _Engine("cloud", True, cloud_fails)
    registry = SpeechProviderRegistry()
    registry.register("en", cloud, priority=20)
    registry.register("en", local, priority=5)
    registry.declare_opt_in(cloud, lambda: choice == "cloud")
    registry.declare_choice(lambda: choice)
    return registry, local, cloud


@pytest.mark.asyncio
async def test_nothing_runs_while_recognition_is_not_configured():
    registry, local, cloud = _registry(None)

    with pytest.raises(TranscriptionUnavailableError):
        await registry.transcribe_with_fallback("a.wav", "en")
    with pytest.raises(TranscriptionUnavailableError):
        await registry.transcribe_local("a.wav", "en")

    local.transcribe.assert_not_awaited()
    cloud.transcribe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["local", "cloud"])
async def test_a_failing_engine_is_never_replaced_by_the_other_kind(choice):
    registry, local, cloud = _registry(choice, local_fails=True, cloud_fails=True)
    chosen, other = (local, cloud) if choice == "local" else (cloud, local)

    with pytest.raises(TranscriptionUnavailableError):
        await registry.transcribe_with_fallback("a.wav", "en")

    chosen.transcribe.assert_awaited_once()
    other.transcribe.assert_not_awaited()


@pytest.mark.asyncio
async def test_audio_of_undecided_language_is_not_recognised_when_a_provider_is_chosen():
    """It may not be sent (#23663), and this server does not stand in for the provider."""
    registry, local, cloud = _registry("cloud")

    with pytest.raises(TranscriptionUnavailableError):
        await registry.transcribe_local("a.wav", "en")

    local.transcribe.assert_not_awaited()
    cloud.transcribe.assert_not_awaited()


@pytest.mark.parametrize(
    ("saved", "environment", "choice"),
    [
        (None, "", None),
        ("unconfigured", "deepgram", None),
        ("unreadable", "deepgram", None),
        ("none", "", "local"),
        ("deepgram", "", "deepgram"),
        (None, "deepgram", "deepgram"),
        (None, "none", "local"),
    ],
)
def test_what_is_saved_means(monkeypatch, saved, environment, choice):
    """A new install is not configured; an install that had a provider keeps it."""
    monkeypatch.setattr(selection, "_stored", lambda: saved)
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", environment)

    assert selection.recognition_choice() == choice


def test_the_local_engine_is_not_loaded_while_not_configured(monkeypatch):
    from media.audio import pipeline

    monkeypatch.setattr(selection, "recognition_choice", lambda: None)
    monkeypatch.setattr(pipeline, "_TRANSFORMERS_AVAILABLE", True)
    load = []
    monkeypatch.setattr(pipeline, "_attempt_load", lambda: load.append(1))

    assert pipeline.get_whisper_pipeline() is None
    assert load == []


@pytest.mark.parametrize(("saved", "environment"), [("unheard-of", ""), (None, "unheard-of")])
def test_a_name_that_is_no_providers_chooses_nothing(monkeypatch, saved, environment):
    monkeypatch.setattr(selection, "_stored", lambda: saved)
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", environment)

    assert selection.recognition_choice() is None


@pytest.mark.parametrize(("choice", "asked"), [("local", "openai/whisper-small"), ("deepgram", "/cache/snapshot")])
def test_only_a_chosen_server_engine_may_load_by_name(monkeypatch, choice, asked):
    """With a provider chosen the model loads from its cached directory, which asks the hub nothing."""
    from media.audio import pipeline

    built = []
    monkeypatch.setattr(selection, "recognition_choice", lambda: choice)
    monkeypatch.setattr(pipeline.model_load, "local_copy", lambda model_id: "/cache/snapshot")
    monkeypatch.setattr(pipeline.cpu_fallback, "load_kwargs", lambda detect, on_cpu: {"device": "cpu"})
    monkeypatch.setattr(pipeline.cpu_fallback, "build_with_fallback", lambda build, again, off: build(off))
    monkeypatch.setattr(pipeline, "hf_pipeline", lambda task, **kwargs: built.append(kwargs["model"]))

    pipeline.build_speech_pipeline("openai/whisper-small", "a-revision")

    assert built == [asked]


@pytest.mark.asyncio
async def test_the_audio_a_provider_is_sent_is_read_off_the_event_loop(tmp_path, monkeypatch):
    from voice_processing.providers.cloud import base as cloud_base
    from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider

    seen: list[int] = []
    provider = DeepgramProvider()
    monkeypatch.setattr(provider, "_ready_key", AsyncMock(return_value="key"))
    monkeypatch.setattr(provider, "_call_api", AsyncMock(return_value=[]))
    opened = lambda path, mode: seen.append(threading.get_ident()) or io.BytesIO(b"sound")  # noqa: E731
    monkeypatch.setattr(cloud_base, "open", opened, raising=False)

    await provider.transcribe(str(tmp_path / "a.wav"), "en")

    assert seen and threading.get_ident() not in seen
