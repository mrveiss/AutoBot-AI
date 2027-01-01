# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests recognise and speak on this host unless they say otherwise; a real install starts not configured
(#24187, #23066)."""

import sys

import pytest


@pytest.fixture(autouse=True)
def local_speech_recognition(monkeypatch, tmp_path):
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "none")
    monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", "local")
    # A speech provider asks Redis whether a key changed before it resolves one; CI has no Redis.
    monkeypatch.setattr("services.provider_key_generation.rehydrate_if_changed", lambda: None)
    # One test's take-over is not the next one's.
    record = tmp_path / "speech_recognition.taken_over"
    monkeypatch.setattr("voice_processing.providers.selection._record_path", lambda: record)
    # CI holds no model cache; a test about a missing default model patches this itself.
    if gate := sys.modules.get("media.audio.model_gate"):
        monkeypatch.setattr(gate, "default_model_here", lambda: True)
