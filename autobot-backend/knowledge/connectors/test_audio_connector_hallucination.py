# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whisper hallucinations must not be ingested into the knowledge base (#13104).

Ingesting a phantom sentence would put text in the KB that no source ever
contained, and unlike a phantom voice turn it persists. The pinned pipeline
returns text only, so the gate is the energy measured from the recording (#23678).
"""

from knowledge.connectors.audio_connector import _reject_hallucinated_transcript
from voice_processing.hallucination_filter import SILENCE_RMS_THRESHOLD

_AUDIBLE = 0.5
_SILENT = SILENCE_RMS_THRESHOLD / 10


class TestEnergyGate:
    def test_silent_audio_discards_even_plausible_text(self):
        assert _reject_hallucinated_transcript("the quarterly figures were strong", "en", _SILENT) == ""

    def test_audible_audio_keeps_the_transcript(self):
        text = "the quarterly figures were strong"
        assert _reject_hallucinated_transcript(text, "en", _AUDIBLE) == text

    def test_a_subtitle_credit_is_discarded_even_on_audible_audio(self):
        assert _reject_hallucinated_transcript("Subtitles by the Amara.org community", "en", _AUDIBLE) == ""

    def test_a_sign_off_on_audible_audio_is_kept(self):
        assert _reject_hallucinated_transcript("Thanks for watching!", "en", _AUDIBLE) == "Thanks for watching!"


class TestDiscardIsDiagnosable:
    def test_discarded_ingestion_is_logged_without_the_text(self, caplog):
        """An uploaded recording: the discard and its reason stay visible, what was said does not (#24344)."""
        said = "my quiet zebra sentence"
        with caplog.at_level("INFO"):
            assert _reject_hallucinated_transcript(said, "en", _SILENT) == ""

        assert "silence floor" in caplog.text
        assert f"before ingestion (language=en, length={len(said)})" in caplog.text
        assert "zebra" not in caplog.text
