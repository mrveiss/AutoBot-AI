# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: the paths with their own local model follow the choice too, and never run it instead of a provider."""

import contextlib
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from api import voice
from autobot_shared.ssot_hf_models import language_speech_model
from knowledge.connectors import audio_connector
from media.audio import chunked_transcription, long_upload, pipeline, recorded_model
from voice_processing import by_choice
from voice_processing import providers as speech
from voice_processing.providers import selection, unnamed_language


@pytest.fixture
def chosen(monkeypatch):
    """Set the choice; decoding copies nothing and the registry is a recording stand-in."""
    registry = AsyncMock()
    # a provider that needs a language and takes any named one, unless a test says otherwise
    registry.get_all_providers = MagicMock(side_effect=lambda code: [] if code == speech.AUTO_LANGUAGE else [code])
    registry.transcribe_with_fallback.return_value = speech.ProviderTranscription(
        None, [speech.TranscriptSegment("said", 0.0, 1.0, 0.9)]
    )
    monkeypatch.setattr(speech, "get_speech_provider_registry", lambda: registry)
    monkeypatch.setattr("media.audio.ffmpeg_service.FFmpegService.extract_audio", AsyncMock())

    @contextlib.asynccontextmanager
    async def decoded(data, target_rate=16_000):
        yield np.zeros(160, dtype=np.float32)

    monkeypatch.setattr("media.audio.decode.decoded_audio", decoded)

    def choose(value):
        monkeypatch.setattr(selection, "recognition_choice", lambda: value)
        return registry

    return choose


@pytest.mark.asyncio
async def test_this_server_chosen_leaves_the_caller_to_its_own_model(chosen):
    registry = chosen(selection.LOCAL)

    assert await by_choice.clip_result(b"audio", "en") is None
    registry.transcribe_with_fallback.assert_not_awaited()


@pytest.mark.asyncio
async def test_not_configured_is_answered_as_that(chosen):
    chosen(None)

    with pytest.raises(by_choice.RecognitionRefused) as refused:
        await by_choice.clip_result(b"audio", "en")

    assert (refused.value.status_code, refused.value.detail) == (503, by_choice.NOT_CONFIGURED_DETAIL)


@pytest.mark.asyncio
async def test_a_chosen_provider_gets_the_clip_under_the_short_language_code(chosen):
    registry = chosen("deepgram")

    result = await by_choice.clip_result(b"audio", "lv-LV")

    assert result["text"] == "said"
    assert registry.transcribe_with_fallback.await_args.args[1] == "lv"


@pytest.mark.asyncio
async def test_a_failed_provider_is_an_error_and_no_local_model_runs(chosen, monkeypatch):
    registry = chosen("deepgram")
    registry.transcribe_with_fallback.side_effect = speech.TranscriptionUnavailableError(
        "en", ["down"], code=speech.PROVIDER_FAILED
    )
    local = AsyncMock()
    monkeypatch.setattr(voice, "_transcribe_with_whisper", local)

    with pytest.raises(by_choice.RecognitionRefused) as refused:
        await by_choice.clip_result(b"audio", "en")

    assert refused.value.status_code == 502
    local.assert_not_awaited()


class _NeedsALanguage(speech.SpeechProvider):
    is_external = True
    provider_name = property(lambda self: "needs one")
    supported_languages = property(lambda self: ["en"])

    def is_available(self) -> bool:
        return True

    async def transcribe(self, audio_path, language=None):
        raise AssertionError("nothing may be sent")


@pytest.mark.asyncio
@pytest.mark.parametrize("hint", ["", "lv"])  # "lv": the provider does not take it, and nobody said it
async def test_a_clip_nobody_could_name_is_refused_as_language_not_set(chosen, monkeypatch, hint):
    chosen("tilde")
    registry = speech.SpeechProviderRegistry()
    provider = _NeedsALanguage()
    registry.register("en", provider)
    registry.declare_opt_in(provider, lambda: True)
    registry.declare_choice(lambda: "tilde")
    monkeypatch.setattr(speech, "get_speech_provider_registry", lambda: registry)
    monkeypatch.setattr(by_choice, "_heard_language", AsyncMock(return_value=""))
    monkeypatch.setattr(unnamed_language, "configured_speech_language", lambda: None)
    monkeypatch.setattr("voice_processing.providers.configured_speech_language", lambda: None)

    with pytest.raises(by_choice.RecognitionRefused) as refused:
        await by_choice.clip_result(b"audio", "", hint)

    assert "stt_language" in refused.value.detail


@pytest.mark.asyncio
async def test_knowledge_base_audio_goes_to_the_chosen_provider(chosen, monkeypatch):
    chosen("deepgram")
    in_pieces = AsyncMock()
    monkeypatch.setattr(chunked_transcription, "transcribe_in_pieces", in_pieces)

    transcript = await audio_connector._transcribe_with_pipeline("talk.mp3", "en", 60.0)

    assert transcript.text == "said"
    in_pieces.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_file_entry_of_the_pipeline_follows_the_choice(chosen, monkeypatch):
    chosen("deepgram")
    loaded = AsyncMock()
    monkeypatch.setattr(pipeline, "_transcribe_file_blocking", loaded)

    assert await pipeline.transcribe_file("talk.wav", language="en") == "said"
    loaded.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("heard", "sent"), [("ru", "ru"), ("", speech.AUTO_LANGUAGE)])
async def test_a_provider_that_detects_gets_what_was_heard_and_never_the_hint(chosen, monkeypatch, heard, sent):
    registry = chosen("deepgram")
    registry.get_all_providers.side_effect = lambda code: [object()]
    monkeypatch.setattr(by_choice, "_heard_language", AsyncMock(return_value=heard))

    await by_choice.clip_result(b"audio", "", "lv")

    assert registry.transcribe_with_fallback.await_args.args[1] == sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chosen_language", "heard", "setting", "hint", "sent"),
    [
        ("ru", "de", "en", "lv", "ru"),
        ("", "de", "en", "lv", "de"),
        ("", "", "en", "lv", "en"),
        ("", "", None, "lv-LV", "lv"),
        ("", "", None, "not a language", speech.AUTO_LANGUAGE),
    ],
)
async def test_a_provider_that_needs_a_language_gets_the_hint_only_when_nothing_else_decides(
    chosen, monkeypatch, chosen_language, heard, setting, hint, sent
):
    registry = chosen("tilde")
    monkeypatch.setattr(by_choice, "_heard_language", AsyncMock(return_value=heard))
    monkeypatch.setattr(unnamed_language, "configured_speech_language", lambda: setting)

    await by_choice.clip_result(b"audio", chosen_language, hint)

    assert registry.transcribe_with_fallback.await_args.args[1] == sent


@pytest.mark.parametrize(
    ("language", "setting", "hint", "here", "picks"),
    [
        ("", None, "lv", True, "lv"),
        ("", None, "lv-LV", True, "lv"),
        ("", None, "lv", False, ""),
        ("", None, "en", True, ""),
        ("", "en", "lv", True, ""),
        ("", None, "not a language", True, ""),
        ("ru", None, "lv", True, "ru"),
    ],
)
def test_a_hint_picks_a_model_only_when_its_language_has_one_installed(
    monkeypatch, language, setting, hint, here, picks
):
    monkeypatch.setattr(unnamed_language, "configured_speech_language", lambda: setting)
    monkeypatch.setattr(recorded_model, "installed", lambda model_id: here)

    assert unnamed_language.model_language(language, hint) == picks


@pytest.fixture
def models(monkeypatch):
    """A loaded Latvian model and a default one; the hint names Latvian."""
    own, default = object(), object()
    monkeypatch.setattr(unnamed_language, "configured_speech_language", lambda: None)
    monkeypatch.setattr(recorded_model, "installed", lambda model_id: True)
    monkeypatch.setitem(recorded_model._loaded, language_speech_model("lv").model_id, own)
    return own, default


@pytest.mark.parametrize(("own_runs", "given"), [(True, "lv"), (False, "")])
def test_the_hinted_language_reaches_the_own_model_and_not_the_default_one(monkeypatch, models, own_runs, given):
    pipe = models[0] if own_runs else models[1]
    asked = []
    monkeypatch.setattr(recorded_model, "recorded_pipeline", lambda loader, language: (pipe, None))
    monkeypatch.setattr(voice, "_whisper_sync", lambda *args: asked.append(args[3]) or {"language": "unknown"})

    answer = voice._load_and_transcribe(b"audio", "audio/wav", "", "lv")

    assert asked == [given]
    assert answer["language"] == (given or "unknown")


@pytest.mark.asyncio
@pytest.mark.parametrize(("own_runs", "given"), [(True, "lv"), (False, "")])
async def test_the_pieces_of_a_long_upload_follow_the_same_rule(monkeypatch, models, own_runs, given):
    pipe = models[0] if own_runs else models[1]
    piece = AsyncMock(return_value=("labdien", 0.5))
    monkeypatch.setattr(chunked_transcription, "_load_model", AsyncMock(return_value=pipe))
    monkeypatch.setattr(chunked_transcription, "_bounded_piece", piece)
    monkeypatch.setattr(chunked_transcription, "plan_pieces", lambda energy: [(0, 1)])
    monkeypatch.setattr(chunked_transcription, "holds_speech", lambda levels: True)
    energy = MagicMock(window_seconds=1.0, levels=[1.0])

    transcript = await chunked_transcription.transcribe_in_pieces(
        "a.wav", energy, language="", piece_timeout=1.0, keep=lambda text, rms: text, model_language="lv"
    )

    assert piece.await_args.args[3] == given
    assert transcript.given_language == given


@pytest.mark.asyncio
async def test_the_route_gives_the_picked_language_to_the_long_and_the_live_path(monkeypatch, models):
    in_pieces, live = AsyncMock(return_value=None), AsyncMock(return_value={"text": "labdien"})
    monkeypatch.setattr(long_upload, "transcribe_if_long", in_pieces)
    monkeypatch.setattr(recorded_model, "run_live_inference", live)

    await voice._transcribe_with_whisper(b"audio", "audio/wav", "", "lv")

    assert in_pieces.await_args.args == (b"audio", "", "lv")
    assert live.await_args.args == ("lv", voice._load_and_transcribe, b"audio", "audio/wav", "", "lv")
