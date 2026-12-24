# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SpeechProvider → STTProtocol adapter (#11559).

Adapts the language-keyed ``voice_processing.providers`` registry to the
``integrations.protocols.STTProtocol`` surface so capability
consumers can resolve STT without knowing the concrete provider.

Transcription results are normalised from ``TranscriptSegment`` dataclasses to
plain dicts (keys: ``text``, ``start_time``, ``end_time``, ``confidence``).

Import is lazy so heavy voice-processing deps are only pulled in when audio is
transcribed.  Missing deps are logged and registration is skipped
(mirrors the TTS registration pattern in ``capability_registry.py``).
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class SpeechProviderSTTAdapter:
    """Adapts the speech provider registry, for one language, to ``STTProtocol``.

    No provider instance is held: every call goes through ``transcribe_with_fallback``, so who may
    hear the audio is decided at that moment (#18233).
    """

    def __init__(self, language: str) -> None:
        self._language = language

    async def transcribe(self, audio_path: str, language: str | None = None) -> list[dict]:
        """Transcribe audio at *audio_path* through the speech provider registry.

        Args:
            audio_path: Filesystem path to the audio file.
            language:   Optional BCP-47 language; the adapter's own when omitted.

        Returns:
            List of transcript-segment dicts (``text``, ``start_time``,
            ``end_time``, ``confidence``).  Returns ``[]`` when nothing could transcribe.
        """
        from voice_processing.providers import get_speech_provider_registry

        try:
            registry = get_speech_provider_registry()
            outcome = await registry.transcribe_with_fallback(audio_path, language or self._language)
        except Exception as exc:
            logger.warning("SpeechProviderSTTAdapter.transcribe failed: %s", exc)
            return []
        return [_segment_to_dict(seg) for seg in outcome.segments]


def _segment_to_dict(segment) -> dict:
    """Convert a ``TranscriptSegment`` dataclass to a plain dict."""
    return {
        "text": segment.text,
        "start_time": float(segment.start_time),
        "end_time": float(segment.end_time),
        "confidence": float(segment.confidence),
    }
