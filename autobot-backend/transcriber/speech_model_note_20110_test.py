# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A recording keeps the note of a model fallback, whichever turn it happened in (#20110)."""

from unittest.mock import MagicMock

from media.audio.recorded_model import ModelChoice
from transcriber.orchestrator import _run_metadata


def test_a_later_turn_without_a_note_does_not_hide_an_earlier_fallback():
    noted = ModelChoice("base", "rev", "language_model_not_installed")
    stored = _run_metadata(MagicMock(), [noted, ModelChoice("other", "rev")])
    assert (stored["speech_model"], stored["speech_model_note"]) == ("base", "language_model_not_installed")
