# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which retrieval legs a dict-shaped ``KB.search`` runs, for :class:`knowledge.search.SearchMixin` (#19608).

Extracted from ``search.py``. The enhanced and advanced modes come through here. The read opt-outs are
passed to every leg that would otherwise withhold; the outer ``search()`` applies and audits them once.
The keyword leg withholds nothing itself, so it takes no flag.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Dict, List, Set

from constants.threshold_constants import CategoryDefaults
from knowledge.search_components.hybrid_search import HybridSearcher


class RetrievalLegsMixin:
    """The semantic, keyword and hybrid legs of a knowledge-base search."""

    async def _execute_search_by_mode(
        self,
        mode: str,
        processed_query: str,
        fetch_limit: int,
        category: str | None,
        board_filter: Dict[str, Any] | None = None,
        include_unservable: bool = False,
        include_quarantined: bool = False,
    ) -> List[Dict[str, Any]]:
        """Execute search based on mode. Issue #281: Extracted helper.

        Issue #3242: board_filter is merged with category filters so that
        ChromaDB ``where`` clauses include the board_id constraint.
        """
        opt_outs = {"include_unservable": include_unservable, "include_quarantined": include_quarantined}
        filter_parts: Dict[str, Any] = {}
        if category:
            filter_parts["category"] = category
        if board_filter:
            filter_parts.update(board_filter)

        if mode == CategoryDefaults.SEARCH_MODE_KEYWORD:
            return await self._keyword_search(processed_query, fetch_limit, category)
        if mode == CategoryDefaults.SEARCH_MODE_SEMANTIC:
            return await self._dispatch_search(
                processed_query, top_k=fetch_limit, filters=filter_parts or None, mode="vector", **opt_outs
            )
        return await self._hybrid_search(processed_query, fetch_limit, category, board_filter=board_filter, **opt_outs)

    async def _hybrid_search(
        self,
        query: str,
        limit: int,
        category: str | None = None,
        board_filter: Dict[str, Any] | None = None,
        include_unservable: bool = False,
        include_quarantined: bool = False,
    ) -> List[Dict[str, Any]]:
        """Perform hybrid search combining semantic and keyword results.

        Issue #3242: board_filter is threaded through to the HybridSearcher so
        the semantic leg receives the ChromaDB ``where`` clause.
        """
        searcher = self._get_hybrid_searcher()
        if include_unservable or include_quarantined:
            # The shared searcher's semantic leg is the gated search(): it would withhold again.
            semantic = partial(
                self._dispatch_search,
                include_unservable=include_unservable,
                include_quarantined=include_quarantined,
            )
            searcher = HybridSearcher(semantic, self._keyword_search)
        return await searcher.search(query, limit, category, board_filter=board_filter)

    async def _execute_multi_query_search(
        self,
        queries: List[str],
        mode: str,
        fetch_limit: int,
        category: str | None,
        include_unservable: bool = False,
        include_quarantined: bool = False,
    ) -> List[Dict[str, Any]]:
        """Execute search across multiple query variations (Issue #398: extracted)."""
        all_results: List[Dict[str, Any]] = []
        seen_ids: Set[str] = set()

        for search_query in queries:
            query_results = await self._execute_search_by_mode(
                mode,
                search_query,
                fetch_limit,
                category,
                include_unservable=include_unservable,
                include_quarantined=include_quarantined,
            )
            for result in query_results:
                result_id = result.get("metadata", {}).get("fact_id") or result.get("node_id", "")
                if result_id not in seen_ids:
                    seen_ids.add(result_id)
                    result["matched_query"] = search_query
                    all_results.append(result)

        return all_results
