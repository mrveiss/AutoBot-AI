# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Chunk Model - ProcessedChunk representation for ECL pipeline.

Issue #759: Knowledge Pipeline Foundation - Extract, Cognify, Load (ECL).
"""

from typing import Any, Dict
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from autobot_shared.time_utils import now_utc

from ._serialization import IsoDatetime


class ProcessedChunk(BaseModel):
    """
    Represents a processed chunk of text from a document.

    Each chunk maintains references to its source document and position
    within that document, along with metadata for downstream processing.
    """

    id: UUID = Field(default_factory=uuid4, description="Unique chunk identifier")
    content: str = Field(..., description="Chunk text content")
    document_id: UUID = Field(..., description="Source document ID")
    chunk_index: int = Field(..., description="Position in document (0-based)")
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Additional metadata (language, section, etc.)",
    )
    document_type: str = Field(
        default="unknown",
        description="Document classification (technical, narrative, etc.)",
    )
    start_offset: int = Field(default=0, description="Character offset where chunk starts in document")
    end_offset: int = Field(default=0, description="Character offset where chunk ends in document")
    created_at: IsoDatetime = Field(default_factory=now_utc, description="Chunk creation timestamp")
