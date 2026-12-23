# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Helpers of the knowledge audio routes in ``api/knowledge.py`` (#18014, #23209, #23678)."""

from fastapi import HTTPException

from api.schemas_knowledge_audio import AudioIngestRequest
from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_SIZE, whisper_size


def form_whisper_model(value: object) -> str:
    """The multipart ``whisper_model`` field, checked like the URL route's; an unknown size is a 400."""
    try:
        return whisper_size(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Unknown whisper_model size") from exc


def audio_ingest_message(requested: str, word_count: int) -> str:
    """The success message, naming the model that transcribed whatever size was requested."""
    used = f"Whisper {SPEECH_TO_TEXT_SIZE}"
    if requested != SPEECH_TO_TEXT_SIZE:
        used += f"; the requested size {requested} is not available"
    return f"Audio transcribed with {used}, and indexed ({word_count} words)"


__all__ = ["AudioIngestRequest", "audio_ingest_message", "form_whisper_model"]
