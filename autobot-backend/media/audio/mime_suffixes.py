# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""MIME type -> temp-file suffix for the one Whisper transcription path (#17780)."""

#: There were two of these maps, already drifted: this one had 8 entries and
#: ``api/voice.py`` had 6, missing ``audio/aac`` and ``audio/flac``. The same
#: mapping in two places is one mapping that disagrees with itself, so the
#: superset lives here and both callers read it.
WHISPER_MIME_SUFFIXES = {
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/webm": ".webm",
}


def suffix_for_mime(mime: str) -> str:
    """Temp-file suffix for *mime*, defaulting to ``.wav`` as both callers did."""
    return WHISPER_MIME_SUFFIXES.get(mime, ".wav")
