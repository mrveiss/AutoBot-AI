# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The keyword leg of ``AdvancedRAGOptimizer``, and what it answers alone when semantic search is down (#22373).

Split from ``advanced_rag_optimizer.py`` to keep that file under its size limit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List, Tuple

from autobot_shared.embedding_model import SearchFailedError
from autobot_shared.logging_manager import get_llm_logger
from knowledge.serving import servable

if TYPE_CHECKING:
    from advanced_rag_optimizer import RankedResult

logger = get_llm_logger("advanced_rag_optimizer")


class KeywordLegMixin:
    """Uses the optimizer's ``kb``, keyword scorer and hybrid combiner."""

    async def _keyword_leg(self, query: str) -> Tuple[List[Dict], List[RankedResult]]:
        """The facts that may be served now, and their keyword hits; a failure is a failed leg."""
        try:
            # rejected, expired and not-yet-valid never rank; a failing store is a failure, not "no facts"
            facts = servable(await self.kb.get_all_facts(raise_on_error=True))
            return facts, self._perform_keyword_search(query, facts)
        except Exception as e:
            logger.error("Keyword search failed: %s", e)
            raise SearchFailedError("keyword search failed") from e

    def _keyword_only_hits(self, query: str, facts: List[Dict], found: List[RankedResult]) -> List[RankedResult]:
        """What answers without semantic search: facts matched on the query's terms, not on the scorer's.

        *found* (the scorer's hits) stands when the query is stop words only. Semantic hits in it are kept.
        """
        from services.context_sufficiency import keyword_hit_score  # noqa: PLC0415 -- it imports LLM modules

        if keyword_hit_score(query, "") is None:
            return found
        scored = [(fact, keyword_hit_score(query, fact.get("content", ""))) for fact in facts]
        matched = [self._create_keyword_result(fact, score) for fact, score in scored if score]
        semantic = [result for result in found if result.semantic_score]
        return self._combine_hybrid_results(semantic, matched)[: self.max_results_per_stage]
