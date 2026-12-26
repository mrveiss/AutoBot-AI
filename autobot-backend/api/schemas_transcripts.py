# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Transcript API schemas for AI analysis and KB integration (MVA-2176).
"""

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class AnalysisType(str, Enum):
    """Supported transcript analysis types."""

    SUMMARIZE = "summarize"
    KEY_FACTS = "key_facts"
    PROTOCOL = "protocol"
    CUSTOM = "custom"


class TranscriptAnalyzeRequest(BaseModel):
    """Request for WebSocket transcript analysis."""

    analysis_type: AnalysisType = Field(..., description="Type of analysis to perform")
    custom_prompt: Optional[str] = Field(
        None,
        description="Custom prompt for CUSTOM analysis type",
        max_length=2000,  # Security: prevent prompt injection via excessive input
    )
    context: Optional[str] = Field(
        None,
        description="Additional context for analysis",
        max_length=1000,  # Security: prevent prompt injection via excessive input
    )
    language: Optional[str] = Field(
        None, pattern=r"^[a-z]{2,3}$", description="Answer language; the meeting's main language when not given"
    )


class TranscriptKBPushRequest(BaseModel):
    """Request to push transcript segment to Knowledge Base."""

    segment_text: str = Field(..., description="Transcript segment text to push to KB", max_length=50000)
    segment_start: Optional[float] = Field(None, description="Start time of segment in seconds")
    segment_end: Optional[float] = Field(None, description="End time of segment in seconds")
    # Security: Use explicit allowed fields instead of open dict to prevent mass assignment
    speaker: Optional[str] = Field(None, description="Speaker name", max_length=200)
    confidence: Optional[float] = Field(None, description="Transcription confidence score", ge=0.0, le=1.0)
    language: Optional[str] = Field(None, description="Transcript language code", max_length=10)


class TranscriptKBPushResponse(BaseModel):
    """Response from KB push operation."""

    success: bool = Field(..., description="Whether KB push succeeded")
    doc_id: Optional[str] = Field(None, description="Document ID in KB if successful")
    message: str = Field(..., description="Status message")
