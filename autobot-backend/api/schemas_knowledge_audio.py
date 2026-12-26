# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request schema of URL-based audio ingest (split out of schemas_knowledge.py, #23209, #23678)."""

from typing import List

from pydantic import BaseModel, Field, field_validator

from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_SIZE, whisper_size


class AudioIngestRequest(BaseModel):
    """Request body for POST /api/knowledge_base/audio (URL-based ingestion)."""

    url: str = Field(..., min_length=1, max_length=2000, description="YouTube URL or direct audio/video URL")
    title: str = Field(default="", max_length=500)
    category: str = Field(default="audio", max_length=100)
    tags: List[str] = Field(default_factory=list)
    # Validated for compatibility only: the pinned pipeline size transcribes, and the response says so.
    whisper_model: str = Field(default=SPEECH_TO_TEXT_SIZE, description="Whisper model size")
    language: str | None = Field(default=None, max_length=10, description="ISO-639-1 language hint")

    @field_validator("whisper_model")
    @classmethod
    def validate_whisper_model(cls, v: str) -> str:
        return whisper_size(v)

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v: list) -> list:
        if len(v) > 20:
            raise ValueError("Maximum 20 tags allowed")
        return [str(t)[:50] for t in v]
