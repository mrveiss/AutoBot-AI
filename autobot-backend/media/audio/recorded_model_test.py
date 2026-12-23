# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Recorded files may use a larger pinned model; a small host falls back and says so (#23664)."""

from unittest.mock import MagicMock

from autobot_shared.pinned_model_registry import get_pinned_revision, pinned_weight_files
from autobot_shared.ssot_hf_models import RECORDED_SPEECH_MODELS, SPEECH_TO_TEXT_MODEL
from media.audio import recorded_model


def test_every_selectable_model_has_a_revision_and_weight_digests():
    for model_id in RECORDED_SPEECH_MODELS:
        assert get_pinned_revision(model_id)
        assert pinned_weight_files(model_id)


def test_the_default_is_the_live_speech_model(monkeypatch):
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", raising=False)
    assert recorded_model.select_model().model_id == SPEECH_TO_TEXT_MODEL


def test_a_configured_larger_model_is_chosen_when_memory_allows(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", "openai/whisper-small")
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 100_000)
    choice = recorded_model.select_model()
    assert (choice.model_id, choice.note) == ("openai/whisper-small", None)


def test_a_small_host_uses_the_smaller_model_and_says_why(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_RECORDED_MODEL", "openai/whisper-large-v3-turbo")
    monkeypatch.setattr(recorded_model, "free_memory_mb", lambda: 100)
    loader = MagicMock()
    pipe, choice = recorded_model.recorded_pipeline(loader)
    assert pipe is loader.return_value
    assert (choice.model_id, choice.note) == (SPEECH_TO_TEXT_MODEL, "insufficient_memory")
