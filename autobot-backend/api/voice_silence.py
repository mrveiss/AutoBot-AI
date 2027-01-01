# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The silence-hallucination gate of ``/voice/transcribe`` (#13104), split from ``api/voice.py``."""

from autobot_shared.logging_manager import get_logger
from voice_processing.hallucination_filter import is_silence_hallucination

logger = get_logger(__name__)


def drop_silence_hallucination(text: str, detected_lang: str, requested_lang: str) -> str:
    """Return "" when Whisper hallucinated *text* from silence. Issue #13104.

    This is the route behind hands-free and full-duplex conversation, so an
    unfiltered hallucination here becomes a phantom user turn.

    The transformers ASR pipeline reports neither a language nor a no-speech
    probability, so ``detected_lang`` is always "unknown" and the caller's
    requested language is used instead — without that fallback an unknown
    language disables the phrase tiers and the filter would be dead here.
    """
    filter_lang = detected_lang if detected_lang and detected_lang != "unknown" else (requested_lang or None)
    if not is_silence_hallucination(text, filter_lang):
        return text

    logger.info(
        "Discarded silence hallucination from /voice/transcribe: %r (language=%s)",
        text,
        filter_lang or "unknown",
    )
    return ""
