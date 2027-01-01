# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The live /api/voice/transcribe route must not emit phantom turns (#13104).

This is the route the issue is actually about. `useVoiceConversation.ts` — the
composable that runs walkie-talkie, hands-free and full-duplex modes — POSTs
recorded audio here, so an unfiltered Whisper hallucination on this path is
exactly the "phantom user turn" #13104 describes.

The transformers ASR pipeline returns neither a language nor a no-speech
probability, so these tests also pin the fallback behaviour: the caller's
requested language keys the denylist, and the gates that need audio signals
fail open rather than guessing.
"""

import io
import wave
from unittest.mock import MagicMock

import pytest

from api.voice import TranscriptionFailed, _whisper_sync


def _wav_clip() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(bytes(3200))
    return buffer.getvalue()


_WAV = _wav_clip()  # the route refuses bytes that are no audio (#17993)


def _pipe(text: str, language: str | None = None):
    """Stand-in for the transformers ASR pipeline callable."""
    output = {"text": text}
    if language is not None:
        output["language"] = language
    return MagicMock(return_value=output)


class TestHallucinationsAreDiscardedOnTheLiveRoute:
    def test_structural_artifact_is_discarded(self):
        result = _whisper_sync(_pipe("Subtitles by the Amara.org community"), _WAV, ".wav", "en")

        assert result["text"] == ""
        assert result["confidence"] == 0.0

    def test_outro_artifact_is_discarded_when_no_energy_is_available(self):
        """The pipeline gives no RMS, which is the hands-free hallucination case."""
        result = _whisper_sync(_pipe("Thanks for watching!"), _WAV, ".wav", "en")

        assert result["text"] == ""
        assert result["confidence"] == 0.0

    def test_bare_audio_tag_is_discarded_without_any_language(self):
        result = _whisper_sync(_pipe("[BLANK_AUDIO]"), _WAV, ".wav", "")

        assert result["text"] == ""

    def test_requested_language_keys_the_denylist(self):
        """The pipeline reports no language, so the form's value must be used.

        Without this fallback the language is "unknown", the denylist is
        disabled by design, and the filter would be dead on the live route.
        """
        assert _whisper_sync(_pipe("Paldies par skatīšanos!"), _WAV, ".wav", "lv")["text"] == ""
        # Same phrase, wrong language key — not an artifact in English.
        assert _whisper_sync(_pipe("Paldies par skatīšanos!"), _WAV, ".wav", "en")["text"] != ""

    def test_detected_language_wins_over_the_requested_one(self):
        result = _whisper_sync(_pipe("Thanks for watching!", language="en"), _WAV, ".wav", "lv")

        assert result["text"] == ""

    def test_discard_is_logged_without_the_text(self, caplog):
        """No silent dropping, and what was said stays out of the log (#24344)."""
        said = "Subtitles by the Amara.org community"
        with caplog.at_level("INFO"):
            _whisper_sync(_pipe(said), _WAV, ".wav", "en")

        assert "subtitle-credit artifact" in caplog.text
        assert f"/voice/transcribe (language=en, length={len(said)})" in caplog.text
        assert "Amara" not in caplog.text


class TestRealSpeechStillTranscribes:
    @pytest.mark.parametrize("transcript", ["okay", "no", "yeah", "bye", "yes", "open the browser"])
    def test_real_answer_survives(self, transcript):
        result = _whisper_sync(_pipe(transcript), _WAV, ".wav", "en")

        assert result["text"] == transcript
        assert result["confidence"] == 0.9

    def test_unknown_language_disables_the_denylist_but_not_the_route(self):
        result = _whisper_sync(_pipe("Thanks for watching!"), _WAV, ".wav", "")

        assert result["text"] == "Thanks for watching!"

    def test_empty_transcript_is_unchanged(self):
        result = _whisper_sync(_pipe(""), _WAV, ".wav", "en")

        assert result["text"] == ""
        assert result["confidence"] == 0.0

    def test_pipeline_failure_is_a_failure_not_an_empty_transcript(self):
        failing = MagicMock(side_effect=RuntimeError("model exploded"))

        with pytest.raises(TranscriptionFailed) as caught:
            _whisper_sync(failing, _WAV, ".wav", "en")

        assert caught.value.status_code == 500
        assert "model exploded" not in str(caught.value)
