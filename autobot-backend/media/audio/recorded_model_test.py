# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Recorded files may use a larger pinned model; a small host falls back and says so (#23664)."""

import contextlib
from unittest.mock import MagicMock

import numpy as np
import pytest

from autobot_shared.pinned_model_registry import ModelIntegrityError, get_pinned_revision, pinned_weight_files
from autobot_shared.ssot_hf_models import RECORDED_SPEECH_MODELS, SPEECH_TO_TEXT_MODEL
from media.audio import pipeline, recorded_model


def test_every_selectable_model_has_a_revision_and_weight_digests():
    for model_id in RECORDED_SPEECH_MODELS:
        assert get_pinned_revision(model_id)
        assert pinned_weight_files(model_id)


def test_the_default_is_the_live_speech_model(monkeypatch):
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", raising=False)
    with recorded_model.tracking_models():
        assert recorded_model.select_model().model_id == SPEECH_TO_TEXT_MODEL


@pytest.fixture()
def larger(monkeypatch):
    """A larger model is configured, the host has the memory for it, and nothing was loaded before."""
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", "openai/whisper-small")
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 100_000)
    for store in ("_loaded", "_retry_at", "_integrity_errors"):
        monkeypatch.setattr(recorded_model, store, {})
    return "openai/whisper-small"


def test_a_configured_larger_model_is_chosen_for_a_recording_and_never_for_live_speech(larger):
    assert recorded_model.select_model().model_id == SPEECH_TO_TEXT_MODEL
    with recorded_model.tracking_models():
        choice = recorded_model.select_model()
    assert (choice.model_id, choice.note) == (larger, None)


@pytest.mark.parametrize(("recording", "asked_for"), [(False, True), (True, "word")])
def test_word_times_are_asked_for_on_recordings_only(monkeypatch, recording, asked_for):
    from voice_processing.providers import whisper_provider

    asked = []

    def model(_path, *, return_timestamps, **_kwargs):
        asked.append(return_timestamps)
        return {"text": " hi", "chunks": [{"text": " hi", "timestamp": (0.0, 0.5)}]}

    monkeypatch.setattr(whisper_provider, "get_whisper_pipeline", lambda: model)
    monkeypatch.setattr(pipeline, "pcm_for_model", lambda _path, **_kw: np.zeros(16000, dtype=np.float32))
    monkeypatch.setattr(whisper_provider.WhisperProvider, "_is_phantom", staticmethod(lambda *_: False))
    provider = whisper_provider.WhisperProvider(word_times=True)
    with recorded_model.tracking_models() if recording else contextlib.nullcontext():
        segments = provider._transcribe_blocking("a.m4a", "en")
    assert asked == [asked_for]
    assert bool(segments[0].words) is recording


def test_a_small_host_uses_the_smaller_model_and_says_why(larger, monkeypatch):
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 100)
    loader = MagicMock()
    with recorded_model.tracking_models():
        pipe, choice = recorded_model.recorded_pipeline(loader)
    assert pipe is loader.return_value
    assert (choice.model_id, choice.note) == (SPEECH_TO_TEXT_MODEL, "insufficient_memory")


def test_a_failed_load_is_tried_again_after_the_retry_window(larger, monkeypatch):
    load = MagicMock(side_effect=[OSError("no network"), ("pipe",)])
    monkeypatch.setattr(recorded_model, "load_verified", load)
    with recorded_model.tracking_models():
        assert recorded_model.recorded_pipeline(MagicMock())[1].note == "load_failed"
        assert recorded_model.recorded_pipeline(MagicMock())[1].note == "load_failed"
        assert load.call_count == 1, "not retried inside the window"
        recorded_model._retry_at[larger] = 0.0
        pipe, choice = recorded_model.recorded_pipeline(MagicMock())
    assert pipe == "pipe" and choice.model_id == larger


def test_a_tampered_model_is_refused_every_time_without_reading_it_again(larger, monkeypatch):
    load = MagicMock(side_effect=ModelIntegrityError("digest"))
    monkeypatch.setattr(recorded_model, "load_verified", load)
    with recorded_model.tracking_models():
        for _ in range(2):
            with pytest.raises(ModelIntegrityError):
                recorded_model.recorded_pipeline(MagicMock())
    assert load.call_count == 1


@pytest.mark.parametrize("live", ["live-pipe", None])
def test_a_stalled_recorded_model_gives_way_to_the_loaded_live_one(larger, monkeypatch, live):
    monkeypatch.setattr(recorded_model.model_load, "stalled", lambda ids: larger in ids)
    monkeypatch.setattr(recorded_model, "loaded_whisper_pipeline", lambda: live)
    with recorded_model.tracking_models():
        fallback = recorded_model.stalled_fallback()
        if live is None:
            assert fallback is None
            return
        pipe, choice = recorded_model.recorded_pipeline(MagicMock(side_effect=AssertionError("loaded")))
    assert pipe == live and (choice.model_id, choice.note) == (SPEECH_TO_TEXT_MODEL, "load_failed")


def test_the_status_names_the_device_of_every_loaded_model(monkeypatch):
    monkeypatch.setattr(recorded_model, "_loaded", {"lv/model": MagicMock(device="cpu")})
    monkeypatch.setattr(pipeline, "_whisper_pipeline", MagicMock(device="cuda:0"))
    assert recorded_model.loaded_devices() == {"lv/model": "cpu", recorded_model.WHISPER_MODEL: "cuda:0"}


@pytest.mark.parametrize(("model", "expected"), [(None, None), (MagicMock(device="cuda:0"), "cuda:0")])
def test_the_status_names_the_device_of_the_loaded_wav2vec_model(model, expected):
    from multimodal_processor.processors.voice import VoiceProcessor

    assert VoiceProcessor.wav2vec_device(MagicMock(spec=["wav2vec_model", "device"], wav2vec_model=model)) == expected
