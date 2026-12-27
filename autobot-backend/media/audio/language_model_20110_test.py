# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A language with a speech model of its own uses it, and says so when it cannot (#20110)."""

from unittest.mock import MagicMock

import pytest

from autobot_shared import model_prefetch
from autobot_shared.pinned_model_registry import ModelIntegrityError, get_pinned_revision, pinned_weight_files
from autobot_shared.ssot_hf_models import (
    LANGUAGE_SPEECH_MODELS,
    PREFETCHED_HF_MODELS,
    SPEECH_TO_TEXT_MODEL,
    language_speech_model,
)
from media.audio import pipeline, recorded_model

_LATVIAN = LANGUAGE_SPEECH_MODELS["lv"].model_id


@pytest.fixture
def host(monkeypatch):
    """The model is in the cache, memory is plentiful and nothing was loaded before."""
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", raising=False)
    monkeypatch.delenv("AUTOBOT_STT_LANGUAGE_MODEL_MIN_FREE_MB", raising=False)
    monkeypatch.setattr(recorded_model, "installed", lambda _model_id: True)
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 10**6)
    monkeypatch.setattr(recorded_model, "whisper_device_kwargs", dict)
    for store in ("_loaded", "_retry_at", "_integrity_errors"):
        monkeypatch.setattr(recorded_model, store, {})
    load = MagicMock(return_value=("latvian-pipe",))
    monkeypatch.setattr(recorded_model, "load_verified", load)
    return load


def test_every_language_model_is_pinned_and_never_in_the_default_prefetch():
    for model in LANGUAGE_SPEECH_MODELS.values():
        assert len(get_pinned_revision(model.model_id)) == 40 and pinned_weight_files(model.model_id)
        assert model.model_id not in PREFETCHED_HF_MODELS


@pytest.mark.parametrize("code", ["lv", "lv-LV", "LV", "lat", "lav"])
def test_every_spelling_of_latvian_maps_to_the_one_model(code):
    assert language_speech_model(code) is LANGUAGE_SPEECH_MODELS["lv"]


@pytest.mark.parametrize("code", ["", None, "en", "lt", "auto"])
def test_contrast_other_languages_have_no_model_of_their_own(code):
    assert language_speech_model(code) is None


@pytest.mark.parametrize("recording", [False, True])
def test_latvian_uses_its_own_model_live_and_for_recordings(host, recording):
    live = MagicMock(side_effect=AssertionError("the live model was loaded"))
    if recording:
        with recorded_model.tracking_models():
            pipe, choice = recorded_model.recorded_pipeline(live, "lv")
    else:
        pipe, choice = recorded_model.recorded_pipeline(live, "lv")
    assert (pipe, choice.model_id, choice.note) == ("latvian-pipe", _LATVIAN, None)


def test_contrast_another_language_never_loads_it(host):
    pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "en")
    assert (pipe, choice.model_id, choice.note) == ("live-pipe", SPEECH_TO_TEXT_MODEL, None)
    host.assert_not_called()


@pytest.mark.parametrize(("name", "value"), [("installed", False), ("free_memory_mb", 100)])
def test_without_the_model_or_the_memory_the_live_model_runs_and_the_note_says_so(host, monkeypatch, name, value):
    monkeypatch.setattr(recorded_model, name, lambda *_: value)
    pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "lv")
    assert (pipe, choice.model_id, choice.note) == ("live-pipe", SPEECH_TO_TEXT_MODEL, "language_model_unavailable")
    host.assert_not_called()  # nothing is loaded, so nothing is downloaded


def test_a_load_that_fails_falls_back_with_the_note(host):
    host.side_effect = OSError("no such file")
    pipe, choice = recorded_model.recorded_pipeline(lambda: "live-pipe", "lv")
    assert (pipe, choice.note) == ("live-pipe", "language_model_unavailable")


def test_a_tampered_model_is_refused_not_replaced(host):
    host.side_effect = ModelIntegrityError("digest")
    for _ in range(2):
        with pytest.raises(ModelIntegrityError):
            recorded_model.recorded_pipeline(MagicMock(), "lv")
    assert host.call_count == 1


def test_the_model_is_not_installed_until_every_needed_file_is_cached(monkeypatch):
    hub = pytest.importorskip("huggingface_hub")
    cached = {"model.safetensors"}
    monkeypatch.setattr(hub, "try_to_load_from_cache", lambda _repo, name, **_: "/c" if name in cached else None)
    assert not recorded_model.installed(_LATVIAN)
    cached.update(recorded_model._SUPPORT_FILES)
    assert recorded_model.installed(_LATVIAN)


@pytest.mark.parametrize(("model_id", "extra"), [(_LATVIAN, {"torch_dtype": "float32"}), (SPEECH_TO_TEXT_MODEL, {})])
def test_on_a_cpu_the_language_model_is_loaded_as_float32(monkeypatch, model_id, extra):
    built = MagicMock()
    monkeypatch.setattr(pipeline, "hf_pipeline", built)
    monkeypatch.setattr(pipeline, "whisper_device_kwargs", dict)
    pipeline.build_speech_pipeline(model_id, "rev")
    built.assert_called_once_with("automatic-speech-recognition", model=model_id, revision="rev", **extra)


def test_the_voice_route_asks_for_the_model_of_the_requested_language(monkeypatch):
    from api import voice

    asked = []

    def choose(_loader, language):
        asked.append(language)
        return "pipe", None

    monkeypatch.setattr(recorded_model, "recorded_pipeline", choose)
    monkeypatch.setattr(voice, "_whisper_sync", lambda pipe, *_args: {"text": pipe})
    assert voice._load_and_transcribe(b"audio", "audio/wav", "lv") == {"text": "pipe"}
    assert asked == ["lv"]


@pytest.mark.parametrize(("argv", "expected"), [([], PREFETCHED_HF_MODELS), (["--language", "lv"], (_LATVIAN,))])
def test_the_prefetch_fetches_a_language_model_only_when_asked(monkeypatch, argv, expected):
    ran = []
    monkeypatch.setattr(model_prefetch, "run", lambda models, **_: ran.append(tuple(models)) or [])
    assert model_prefetch.main(argv) == 0
    assert ran == [tuple(expected)]
