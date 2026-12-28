# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Semantic Chunker - Chunks text by semantic boundaries.

Issue #759: Knowledge Pipeline Foundation - Extract, Cognify, Load (ECL).
The algorithm lives in ``utils/token_budget_chunking.py`` (#14485); this is the pipeline's adapter.
"""

from typing import Any, AsyncIterator

from autobot_shared.logging_manager import get_logger
from utils.token_budget_chunking import chunk_by_token_budget

from ..base import BaseExtractor, PipelineContext
from ..models import ProcessedChunk
from ..registry import TaskRegistry

logger = get_logger(__name__)


@TaskRegistry.register_extractor("chunk_text")
class SemanticChunker(BaseExtractor):
    """
    Semantic text chunker with paragraph/heading awareness.

    Chunks by semantic boundaries (paragraphs, headings) rather than
    fixed token counts. Respects configurable max_tokens and overlap.
    """

    def __init__(self, **kwargs):
        """
        Initialize semantic chunker.

        Args:
            max_tokens: Maximum tokens per chunk (default: 512)
            overlap: How many whole segments (paragraphs or sentences, not tokens) a chunk repeats (default: 50)
        """
        self.max_tokens = kwargs.get("max_tokens", 512)
        self.overlap = kwargs.get("overlap", 50)

    async def process(self, input_data: Any, context: PipelineContext) -> AsyncIterator[ProcessedChunk]:
        """
        Chunk text and yield ProcessedChunk objects.

        Args:
            input_data: Document text (str)
            context: Pipeline context

        Yields:
            ProcessedChunk objects
        """
        if not isinstance(input_data, str):
            logger.warning("Input is not string, skipping chunking")
            return

        document_type = context.metadata.get("document_type", "unknown")
        chunks = chunk_by_token_budget(input_data, max_tokens=self.max_tokens, overlap=self.overlap)

        for idx, chunk in enumerate(chunks):
            yield ProcessedChunk(
                content=chunk.text,
                document_id=context.document_id,
                chunk_index=idx,
                metadata={"chunk_method": "semantic"},
                document_type=document_type,
                start_offset=chunk.start_offset,
                end_offset=chunk.end_offset,
            )
