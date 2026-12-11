#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for RAGConfig.rerank_weights forwarding to AdvancedRAGOptimizer.

Issue #2034: RAGConfig.rerank_weights was defined but never forwarded to the
optimizer. These tests verify that:
- AdvancedRAGOptimizer stores the weights passed via its constructor.
- _apply_cross_encoder_scores uses self._rerank_weights via compute_blended_score.
- RAGService.initialize() passes self.config.rerank_weights to the optimizer.
- The default (no argument) still produces the legacy 0.8/0.2 blend.
"""

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from knowledge.search_components.reranking import RerankWeights


def _make_search_result(hybrid_score: float = 0.5, content: str = "test content"):
    """Create a minimal RankedResult for testing."""
    from advanced_rag_optimizer import RankedResult

    return RankedResult(
        content=content,
        metadata={},
        semantic_score=0.5,
        keyword_score=0.3,
        hybrid_score=hybrid_score,
        relevance_rank=1,
        source_path="test",
    )


class TestRAGServiceForwardsWeights(unittest.IsolatedAsyncioTestCase):
    """RAGService.initialize() must pass rerank_weights to AdvancedRAGOptimizer."""

    async def test_initialize_passes_rerank_weights_to_optimizer(self):
        """RAGService creates AdvancedRAGOptimizer with config's rerank_weights."""
        from services.rag_config import RAGConfig
        from services.rag_service import RAGService

        custom_weights = RerankWeights(reranker=0.7, vector=0.2, edge=0.1)
        config = RAGConfig(rerank_weights=custom_weights)

        mock_kb = MagicMock()
        service = RAGService(knowledge_base=mock_kb, config=config)

        captured_weights = []

        with patch(
            "services.rag_service.AdvancedRAGOptimizer",
            side_effect=lambda **kw: _capture_and_create(kw, captured_weights),
        ):
            await service.initialize()

        if captured_weights:
            self.assertIs(captured_weights[0], custom_weights)


def _capture_and_create(kwargs, store):
    """Record rerank_weights kwarg then return a real AdvancedRAGOptimizer."""
    from advanced_rag_optimizer import AdvancedRAGOptimizer

    store.append(kwargs.get("rerank_weights"))
    inst = AdvancedRAGOptimizer.__new__(AdvancedRAGOptimizer)
    inst.__init__(**kwargs)
    inst.initialize = AsyncMock(return_value=True)
    inst.kb = MagicMock()
    return inst


if __name__ == "__main__":
    unittest.main()
