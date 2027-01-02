# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Chat Knowledge Service

Issue #381: Extracted from chat_knowledge_service.py god class refactoring.
Contains the main ChatKnowledgeService class that coordinates knowledge retrieval.
"""

import time
from typing import Any, Dict, List, Tuple

from advanced_rag_optimizer import RankedResult
from autobot_shared.embedding_model import SearchFailedError
from autobot_shared.logging_manager import get_llm_logger
from autobot_shared.partial_search import PartialSearch, mark_degraded, settle_search, was_degraded, with_partial_note
from constants.rag_graph_constants import RAG_SCORE_THRESHOLD
from knowledge.search_filters import KbPrincipal, require_kb_principal
from knowledge.serving import servable
from services.rag_service import RAGService

from .context_enhancer import get_context_enhancer
from .doc_retrieval import DocumentationRetrievalMixin
from .doc_searcher import DocumentationSearcher, get_documentation_searcher
from .grounding import budget_grounded_context, build_grounded_context
from .intent_detector import get_query_intent_detector
from .rag_firewall import inspect_and_quarantine
from .types import Query, QueryIntentResult, QueryKnowledgeIntent

# Issue #556: Standard knowledge categories for chat RAG
KNOWLEDGE_CATEGORIES = {
    "system_knowledge": "OS commands, man pages, system configurations",
    "user_knowledge": "User-specific facts, preferences, learned behaviors",
    "autobot_knowledge": "AutoBot documentation, capabilities, how-to guides",
}

logger = get_llm_logger("chat_knowledge_service")


class ChatKnowledgeService(DocumentationRetrievalMixin):
    """
    Service for retrieving and formatting knowledge for chat interactions.

    This service acts as a bridge between the chat workflow and the RAG system,
    providing knowledge retrieval with appropriate filtering and formatting.

    Issue #249 Phase 2: Now includes smart intent detection to optimize
    when to use knowledge retrieval.

    Issue #250: Added documentation search integration for AutoBot self-awareness.
    DocumentationRetrievalMixin (services/knowledge/doc_retrieval.py) supplies
    the doc-search methods (#16930 review split, to keep this file under its
    size ceiling).
    """

    # Issue #620: Extracted keyword sets from _select_categories_for_intent
    AUTOBOT_KEYWORDS = frozenset(
        {
            "autobot",
            "how do i use",
            "how to use autobot",
            "what can you do",
            "help me with autobot",
            "autobot feature",
            "this tool",
            "your capability",
            "your feature",
        }
    )

    SYSTEM_KEYWORDS = frozenset(
        {
            "command",
            "terminal",
            "bash",
            "shell",
            "linux",
            "install",
            "configure",
            "config",
            "setup",
            "man page",
            "syntax",
            "chmod",
            "chown",
            "grep",
            "awk",
            "sed",
            "systemctl",
            "docker",
            "kubernetes",
            "service",
            "daemon",
            "process",
        }
    )

    USER_KEYWORDS = frozenset(
        {
            "my preference",
            "i like",
            "i prefer",
            "remember that",
            "last time",
            "as i mentioned",
            "my settings",
        }
    )

    def __init__(self, rag_service: RAGService, enable_doc_search: bool = True) -> None:
        """
        Initialize chat knowledge service.

        Args:
            rag_service: Configured RAGService instance
            enable_doc_search: Enable documentation search integration (Issue #250)
        """
        self.rag_service = rag_service
        self.intent_detector = get_query_intent_detector()
        self.context_enhancer = get_context_enhancer()

        # Issue #250: Documentation search integration
        self.doc_searcher: DocumentationSearcher | None = None
        if enable_doc_search:
            self.doc_searcher = get_documentation_searcher()
            self.doc_searcher.initialize()

        logger.info(
            "ChatKnowledgeService initialized with intent detection, " "conversation-aware RAG, doc_search=%s",
            enable_doc_search,
        )

    async def _search_filter_and_format(
        self,
        query: str,
        top_k: int,
        score_threshold: float,
        categories: List[str] | None,
        start_time: float,
        principal: KbPrincipal,
    ) -> Tuple[str, List[Dict]]:
        """Helper for retrieve_relevant_knowledge. Ref: #1088.

        Runs the advanced RAG search, filters by score, formats context and
        citations, then logs timing.

        Returns:
            Tuple of (formatted_context_string, citation_list)
        """
        # Issue #382: metrics unused; Issue #556: pass categories
        results, _ = await self.rag_service.advanced_search(
            query=query, max_results=top_k, enable_reranking=True, categories=categories, principal=principal
        )

        # #18820: the serving predicate's final check -- RAG caches and fallbacks bypass the store.
        degraded = was_degraded(results)  # #22373: keyword-only scores are not held to the semantic threshold
        filtered_results = [
            r
            for r in servable(results)
            if (degraded and not getattr(r, "semantic_score", 0)) or self._filter_by_score([r], score_threshold)
        ]
        context_string = with_partial_note(self.format_knowledge_context(filtered_results), degraded)
        citations = settle_search(self.format_citations(filtered_results), degraded)

        logger.info(
            "Retrieved %d/%d facts (threshold: %s) in %.3fs",
            len(filtered_results),
            len(results),
            score_threshold,
            time.time() - start_time,
        )

        return context_string, citations

    async def retrieve_relevant_knowledge(
        self,
        query: str,
        top_k: int = 5,
        score_threshold: float = RAG_SCORE_THRESHOLD,
        categories: List[str] | None = None,
        *,
        principal: KbPrincipal,
        raise_on_error: bool = False,
    ) -> Tuple[str, List[Dict]]:
        """
        Retrieve relevant knowledge facts for a chat query.

        Issue #16664: ``principal`` (a ``Principal`` or ``SYSTEM_SCOPE``) is required; the facts
        returned are only those it may read. None raises instead of degrading to an unscoped read.

        Issue #556: Added categories parameter for category-based filtering.
        #24536: with ``raise_on_error`` every failure is a ``SearchFailedError``, never an empty result.

        Args:
            query: User's chat message/query
            top_k: Maximum number of knowledge facts to retrieve
            score_threshold: Minimum relevance score (0.0-1.0) to include
            categories: Optional list of categories to filter results
                       (e.g., ["system_knowledge", "user_knowledge", "autobot_knowledge"])

        Returns:
            Tuple of (formatted_context_string, citation_list)
            - formatted_context_string: Knowledge context for LLM prompt
            - citation_list: List of citation dicts with metadata
        """
        start_time = time.time()
        principal = require_kb_principal(principal)  # outside the try: a missing principal must not read as "no facts"

        try:
            return await self._search_filter_and_format(
                query, top_k, score_threshold, categories, start_time, principal
            )
        except SearchFailedError:
            raise  # #22373: the turn says the search failed, never "nothing found"
        except Exception as e:  # graceful degradation - don't break chat flow
            logger.error("Knowledge retrieval failed for query '%s...': %s", query[:50], e)
            if raise_on_error:
                raise SearchFailedError("knowledge search failed") from e
            return "", []

    def _filter_by_score(self, results: List[RankedResult], threshold: float) -> List[RankedResult]:
        """
        Filter search results by relevance score.

        Uses rerank_score if available (more accurate), otherwise falls back
        to hybrid_score.

        Args:
            results: List of search results
            threshold: Minimum score to include (0.0-1.0)

        Returns:
            Filtered list of results meeting threshold
        """
        filtered = []
        for result in results:
            # Issue #788: Defensive check for non-RankedResult items
            if not hasattr(result, "rerank_score"):
                logger.warning("Skipping non-RankedResult item: %s", type(result))
                continue
            # Prefer rerank_score if available (cross-encoder is more accurate)
            score = result.rerank_score if result.rerank_score is not None else result.hybrid_score

            if score >= threshold:
                filtered.append(result)
            else:
                logger.debug(
                    "Filtered out result (score %.3f < %s): %s...",
                    score,
                    threshold,
                    result.content[:80],
                )

        return filtered

    def format_knowledge_context(self, facts: List[RankedResult]) -> str:
        """
        Format knowledge facts into context string for LLM prompt.

        Creates a clean, numbered list of relevant facts that can be
        prepended to the LLM prompt.

        Args:
            facts: List of filtered search results

        Returns:
            Formatted context string for LLM
        """
        # #10652: delegate to the shared builder so the per-fact "[Source N]"
        # labels and grounding instruction stay identical to the compression
        # rebuild path in llm_handler. N aligns with the rank in
        # format_citations() that the frontend displays.
        return build_grounded_context([fact.content for fact in facts])

    def format_citations(self, facts: List[RankedResult]) -> List[Dict]:
        """
        Format facts into citation objects for frontend display.

        Creates structured citation data that can be sent to frontend
        for source attribution.

        Args:
            facts: List of filtered search results

        Returns:
            List of citation dictionaries with metadata
        """
        citations = []

        for i, fact in enumerate(facts, 1):
            score = fact.rerank_score if fact.rerank_score is not None else fact.hybrid_score

            citation = {
                "id": fact.metadata.get("id", f"citation_{i}"),
                "content": fact.content.strip(),
                "score": round(score, 3),
                "source": fact.source_path,
                "rank": i,
                "metadata": {
                    "semantic_score": round(fact.semantic_score, 3),
                    "keyword_score": round(fact.keyword_score, 3),
                    "hybrid_score": round(fact.hybrid_score, 3),
                    "chunk_index": fact.chunk_index,
                },
            }

            if fact.rerank_score is not None:
                citation["metadata"]["rerank_score"] = round(fact.rerank_score, 3)

            citations.append(citation)

        return citations

    def _match_category_keywords(self, query_lower: str, keywords: frozenset, category: str) -> List[str] | None:
        """
        Check if query matches any keywords for a category.

        Issue #620: Extracted from _select_categories_for_intent.

        Args:
            query_lower: Lowercase query string
            keywords: Set of keywords to match
            category: Category name to return if matched

        Returns:
            List containing the category if matched, None otherwise
        """
        if any(kw in query_lower for kw in keywords):
            logger.debug("[Smart Category] Selected: %s", category)
            return [category]
        return None

    def _select_categories_for_intent(
        self,
        intent_result: QueryIntentResult,
        query: str,
    ) -> List[str] | None:
        """
        Select appropriate categories based on query intent.

        Issue #556: Smart category selection for optimized retrieval.
        Issue #620: Refactored to use class constants and helper method.

        Args:
            intent_result: Detected query intent
            query: Original query string

        Returns:
            List of categories to search, or None for all categories
        """
        query_lower = query.lower()

        category_checks = [
            (self.AUTOBOT_KEYWORDS, "autobot_knowledge"),
            (self.SYSTEM_KEYWORDS, "system_knowledge"),
            (self.USER_KEYWORDS, "user_knowledge"),
        ]

        for keywords, category in category_checks:
            result = self._match_category_keywords(query_lower, keywords, category)
            if result:
                return result

        if intent_result.intent == QueryKnowledgeIntent.KNOWLEDGE_QUERY:
            logger.debug("[Smart Category] No specific category - searching all")
            return None

        return None

    def _should_skip_retrieval(self, intent_result: QueryIntentResult, force_retrieval: bool) -> bool:
        """
        Determine if knowledge retrieval should be skipped.

        Issue #665: Extracted from smart_retrieve_knowledge to reduce function length.
        Issue #750: Deduplicated from conversation_aware_retrieve.

        Args:
            intent_result: Query intent detection result
            force_retrieval: If True, never skip retrieval

        Returns:
            True if retrieval should be skipped
        """
        if force_retrieval:
            return False

        if not intent_result.should_use_knowledge:
            logger.info(
                "[RAG] Skipping retrieval - intent=%s, confidence=%.2f",
                intent_result.intent.value,
                intent_result.confidence,
            )
            return True

        return False

    def _log_retrieval_start(
        self,
        intent_result: QueryIntentResult,
        effective_categories: List[str] | None,
    ) -> None:
        """Log the start of smart retrieval operation.

        Args:
            intent_result: Detected query intent.
            effective_categories: Categories to search.

        Issue #620.
        """
        logger.info(
            "[Smart RAG] Retrieving - intent=%s, confidence=%.2f, categories=%s",
            intent_result.intent.value,
            intent_result.confidence,
            effective_categories or "all",
        )

    async def smart_retrieve_knowledge(
        self,
        query: str,
        top_k: int = 5,
        score_threshold: float = RAG_SCORE_THRESHOLD,
        force_retrieval: bool = False,
        categories: List[str] | None = None,
        enable_smart_categories: bool = True,
        *,
        principal: KbPrincipal,
    ) -> Tuple[str, List[Dict], QueryIntentResult]:
        """Smart knowledge retrieval with intent detection.

        Issue #665, #620: Refactored to use extracted helper methods.

        Args:
            query: User's chat message/query
            top_k: Maximum number of knowledge facts to retrieve
            score_threshold: Minimum relevance score (0.0-1.0) to include
            force_retrieval: If True, bypass intent detection and always retrieve
            categories: Optional list of categories to filter results
            enable_smart_categories: If True, automatically select categories

        Returns:
            Tuple of (context_string, citations, intent_result)
        """
        start_time = time.time()
        intent_result = self.intent_detector.detect_intent(query)

        if self._should_skip_retrieval(intent_result, force_retrieval):
            return "", [], intent_result

        effective_categories = self._get_effective_categories(intent_result, query, categories, enable_smart_categories)

        self._log_retrieval_start(intent_result, effective_categories)

        context_string, citations = await self.retrieve_relevant_knowledge(
            query=query,
            top_k=top_k,
            score_threshold=score_threshold,
            categories=effective_categories,
            principal=principal,
        )

        # #16771 AC5: second RAG entry point sharing conversation_aware_retrieve's
        # chokepoint -- see rag_firewall.inspect_and_quarantine's docstring.
        should_block, context_string = await inspect_and_quarantine(
            context_string, context_label=query[:80], citation_lists=(citations,)
        )
        if should_block:
            return "", [], intent_result

        logger.info(
            "[Smart RAG] Completed in %.3fs - %d citations found",
            time.time() - start_time,
            len(citations),
        )

        return context_string, citations, intent_result

    def detect_query_intent(self, query: str) -> QueryIntentResult:
        """
        Detect the intent of a query without performing retrieval.

        Useful for logging, debugging, or making decisions before retrieval.

        Args:
            query: User's chat message

        Returns:
            QueryIntentResult with intent type and recommendation
        """
        return self.intent_detector.detect_intent(query)

    def _enhance_query_with_context(
        self,
        query: str,
        conversation_history: List[Dict[str, str]],
    ) -> Query:
        """
        Enhance query with conversation context (Issue #665: extracted).

        Args:
            query: Original query
            conversation_history: Previous exchanges

        Returns:
            Query with context entities
        """
        enhanced_query = self.context_enhancer.enhance_query(
            query=query,
            conversation_history=conversation_history,
            max_history_items=3,
        )

        if enhanced_query.enhancement_applied:
            logger.info(
                "[Conversation RAG] Query enhanced: '%s...' → '%s...' (entities: %s)",
                query[:50],
                enhanced_query.enhanced_query[:80],
                enhanced_query.context_entities,
            )
        else:
            logger.debug(
                "[Conversation RAG] No enhancement needed for query: '%s...'",
                query[:50],
            )

        return enhanced_query

    def _get_effective_categories(
        self,
        intent_result: QueryIntentResult,
        query: str,
        categories: List[str] | None,
        enable_smart_categories: bool,
    ) -> List[str] | None:
        """
        Determine effective categories for retrieval.

        Issue #665: Extracted from conversation_aware_retrieve for clarity.

        Args:
            intent_result: Detected query intent
            query: Original query string
            categories: Explicitly provided categories (takes priority)
            enable_smart_categories: Whether to auto-select categories

        Returns:
            List of categories to use, or None for all categories
        """
        if categories is not None:
            return categories
        if enable_smart_categories:
            return self._select_categories_for_intent(intent_result, query)
        return None

    def _get_search_query(
        self,
        query: str,
        enhanced_query: Query,
    ) -> str:
        """
        Get the search query to use for retrieval.

        Issue #665: Extracted from conversation_aware_retrieve for clarity.

        Args:
            query: Original query string
            enhanced_query: Enhanced query result from context enhancer

        Returns:
            Enhanced query if enhancement was applied, otherwise original
        """
        if enhanced_query.enhancement_applied:
            return enhanced_query.enhanced_query
        return query

    async def conversation_aware_retrieve(
        self,
        query: str,
        conversation_history: List[Dict[str, str]],
        top_k: int = 5,
        score_threshold: float = RAG_SCORE_THRESHOLD,
        force_retrieval: bool = False,
        categories: List[str] | None = None,
        enable_smart_categories: bool = True,
        *,
        principal: KbPrincipal,
        budget: bool = False,
        model_name: str | None = None,
    ) -> Tuple[str, List[Dict], QueryIntentResult, Query | None]:
        """Conversation-aware knowledge retrieval with context enhancement.

        Issue #249 Phase 3, #556, #665: Uses conversation history to enhance
        queries before RAG retrieval. Combines intent detection with context
        enhancement. Returns (context_string, citations, intent_result,
        enhanced_query). With ``budget`` the context is fitted to ``model_name``'s
        token budget and only the citations kept in it are returned.
        """
        start_time = time.time()
        intent_result = self.intent_detector.detect_intent(query)

        if self._should_skip_retrieval(intent_result, force_retrieval):
            return "", [], intent_result, None

        enhanced_query = self._enhance_query_with_context(query, conversation_history)
        effective_categories = self._get_effective_categories(intent_result, query, categories, enable_smart_categories)
        search_query = self._get_search_query(query, enhanced_query)

        # Perform retrieval from knowledge facts (autobot_memory); the docs leg runs even when this fails
        partial = PartialSearch()
        context_string, citations = await partial.leg(
            self.retrieve_relevant_knowledge(
                search_query, top_k, score_threshold, effective_categories, principal=principal, raise_on_error=True
            ),
            ("", []),
        )

        # Issue #1261, #10658: Search indexed documentation (autobot_docs) and
        # label each chunk as [Source N] continuing from KB source numbering so
        # citation indices are contiguous and the frontend can resolve them.
        doc_results = await partial.leg(self._retrieve_raw_doc_results(query, principal=principal))
        if not citations:
            doc_results = partial.settle(doc_results)  # #22373: a failed leg and nothing found is a failed search
        if doc_results:
            doc_block = self._label_doc_sources(doc_results, citations)
            context_string = doc_block + "\n\n" + context_string if context_string else doc_block
        if partial.degraded:
            mark_degraded(citations)  # #24536: the flag travels with the passages a later lookup shows

        # #16771: chat is a RAG path too; see rag_firewall.inspect_and_quarantine's
        # docstring for the BLOCK/ESCALATE/QUARANTINE contract.
        # #23773: budgeting rebuilds the text from the citations, so it runs before a
        # quarantine scrubs them, and inspects the rebuilt text itself.
        if budget and context_string and citations:
            context_string, citations = await budget_grounded_context(citations, model_name, context_label=query[:80])
            should_block = not context_string
        else:
            should_block, context_string = await inspect_and_quarantine(
                context_string, context_label=query[:80], citation_lists=(citations,)
            )
        if should_block:
            return "", [], intent_result, enhanced_query
        context_string = with_partial_note(context_string, partial.degraded or was_degraded(citations))

        logger.info(
            "[Conversation RAG] Completed in %.3fs - %d citations, " "enhanced=%s, categories=%s, docs=%s",
            time.time() - start_time,
            len(citations),
            enhanced_query.enhancement_applied,
            effective_categories or "all",
            bool(doc_results),
        )
        return context_string, citations, intent_result, enhanced_query

    async def retrieve_combined_knowledge(
        self,
        query: str,
        top_k: int = 5,
        doc_results: int = 3,
        score_threshold: float = RAG_SCORE_THRESHOLD,
        doc_threshold: float = 0.6,
        categories: List[str] | None = None,
        *,
        principal: KbPrincipal,
    ) -> Tuple[str, List[Dict], List[Dict[str, Any]]]:
        """
        Retrieve combined knowledge from RAG and documentation sources.

        Issue #250: Combines general knowledge retrieval with documentation
        search for comprehensive context.

        Issue #556: Added categories parameter for filtering RAG results.

        Args:
            query: User's chat message/query
            top_k: Maximum knowledge facts from RAG
            doc_results: Maximum documentation chunks
            score_threshold: Minimum RAG relevance score
            doc_threshold: Minimum documentation relevance score
            categories: Optional list of categories to filter RAG results

        Returns:
            Tuple of (combined_context, rag_citations, doc_results)
        """
        # Retrieve from both sources in parallel-ish (documentation is sync)
        partial = PartialSearch()
        docs = self.retrieve_documentation(query=query, n_results=doc_results, score_threshold=doc_threshold)
        doc_context, doc_results_list = await partial.leg(docs, ("", []))
        rag = self.retrieve_relevant_knowledge(
            query, top_k, score_threshold, categories, principal=principal, raise_on_error=True
        )
        rag_context, rag_citations = await partial.leg(rag, ("", []))
        if not rag_citations:  # a failed leg and nothing found is a failed search
            doc_results_list = partial.settle(doc_results_list)

        combined_parts = []
        if doc_context:
            combined_parts.append(doc_context)
        if rag_context:
            combined_parts.append(rag_context)

        combined_context = "\n\n".join(combined_parts) if combined_parts else ""

        # #16771 AC5: shares conversation_aware_retrieve's chokepoint. combined_context
        # mixes both sources, so a blocked verdict drops both citation lists.
        should_block, combined_context = await inspect_and_quarantine(
            combined_context, context_label=query[:80], citation_lists=(rag_citations, doc_results_list)
        )
        if should_block:
            return "", [], []

        return with_partial_note(combined_context, partial.degraded), rag_citations, doc_results_list

    async def get_knowledge_stats(self) -> Dict:
        """
        Get statistics about knowledge retrieval service.

        Returns:
            Dictionary with service statistics
        """
        rag_stats = self.rag_service.get_stats()

        stats = {
            "service": "ChatKnowledgeService",
            "rag_service_initialized": rag_stats.get("initialized", False),
            "rag_cache_entries": rag_stats.get("cache_entries", 0),
            "kb_implementation": rag_stats.get("kb_implementation", "unknown"),
            "intent_detector_available": self.intent_detector is not None,
            "context_enhancer_available": self.context_enhancer is not None,
            "doc_searcher_enabled": self.doc_searcher is not None,
        }

        if self.doc_searcher and self.doc_searcher._initialized:
            try:
                doc_count = self.doc_searcher._collection.count()
                stats["documentation_chunks"] = doc_count
            except Exception:
                stats["documentation_chunks"] = 0

        return stats
