# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who a NPU semantic search reads for, and its result cache (#16654).

``search``, ``batch_search`` and ``cross_modal_search`` take the reader and return only what that reader may
read, through the filters of ``knowledge.search_filters``. ``search_store`` returns the store's rows unfiltered:
it is the knowledge base's own NPU backend, whose callers filter. Cached rows are keyed on the reader and on the
KB access-control epoch, so a revocation orphans them.
"""

import dataclasses
import hashlib
import json
import time
from typing import Any, Dict, List, Tuple

from autobot_shared.ssot_constants import QueryDefaults
from knowledge.acl_epoch import trusted_acl_epoch
from knowledge.quarantine import servable_unquarantined
from knowledge.search_filters import (
    SYSTEM_SCOPE,
    KbPrincipal,
    KbReader,
    filter_for_principal,
    filter_for_user_id,
    require_kb_principal,
)
from services.rag_visibility import VISIBILITY_OVERFETCH


class ReaderScopedSearchMixin:
    """The reader-scoped entry points of ``NPUSemanticSearch``, over its unfiltered store reads."""

    async def search(
        self,
        query: str,
        similarity_top_k: int = QueryDefaults.DEFAULT_TOP_K,
        filters: Dict[str, Any] | None = None,
        enable_npu_acceleration: bool = True,
        force_device: Any = None,
        *,
        principal: KbPrincipal | KbReader,
    ) -> Tuple[List[Any], Any]:
        """Semantic search for *principal*: a ``Principal``, ``SYSTEM_SCOPE`` or an explicit read API's ``KbReader``.

        A refused search is reported in ``metrics.error``. #281, #620, #16654, #18185.
        """
        partition = self._cache_partition(principal)  # refuses a missing principal before any read
        fetch = self._fetch_size(similarity_top_k, principal)
        found = await self.search_store(
            query, fetch, filters, enable_npu_acceleration, force_device, partition=partition
        )
        return await self._readable(found, principal, similarity_top_k)

    async def cross_modal_search(
        self,
        query: Any,
        query_modality: str,
        target_modalities: List[str] | None = None,
        limit: int = QueryDefaults.DEFAULT_SEARCH_LIMIT,
        similarity_threshold: float | None = None,
        *,
        principal: KbPrincipal | KbReader,
    ) -> Dict[str, List[Any]]:
        """Per modality, the matches *principal* may read; a row without ownership metadata is withheld."""
        self._cache_partition(principal)  # refuses a missing principal before any read
        fetch = self._fetch_size(limit, principal)
        found = await self._cross_modal_store(query, query_modality, target_modalities, fetch, similarity_threshold)
        kept = await self._permitted([row for rows in found.values() for row in rows], principal)
        allowed = {id(row) for row in kept}
        return {modality: [row for row in rows if id(row) in allowed][:limit] for modality, rows in found.items()}

    @staticmethod
    def _cache_partition(principal: KbPrincipal | KbReader) -> str:
        """The reader's part of a result cache key; ``None`` or any other type is refused."""
        if isinstance(principal, KbReader):
            return principal.key
        principal = require_kb_principal(principal)
        return "" if principal is SYSTEM_SCOPE else principal.user_id

    @staticmethod
    def _fetch_size(wanted: int, principal: KbPrincipal | KbReader) -> int:
        """How many rows to ask the store for, so *wanted* survive the filter.

        A reader that reads everything (an admin's explicit read, the superadmin) gets no surplus: its audit
        entry then names what it is given.
        """
        reads_all = getattr(principal, "is_admin", False) or getattr(principal, "is_superadmin", False)
        return wanted if reads_all else wanted * VISIBILITY_OVERFETCH

    async def _permitted(self, rows: List[Any], principal: KbPrincipal | KbReader) -> List[Any]:
        """The rows of *rows* the reader may read."""
        entries = [
            {"id": (row.metadata or {}).get("fact_id") or row.doc_id, "metadata": row.metadata, "row": row}
            for row in rows
        ]
        knowledge_base = getattr(self, "knowledge_base", None)
        if isinstance(principal, KbReader):
            kept = await filter_for_user_id(entries, knowledge_base, principal)
        else:
            manager = getattr(knowledge_base, "ownership_manager", None)
            kept = await filter_for_principal(entries, principal, manager)
        return [entry["row"] for entry in kept]

    async def _readable(
        self, found: Tuple[List[Any], Any], principal: KbPrincipal | KbReader, limit: int
    ) -> Tuple[List[Any], Any]:
        """At most *limit* of the rows in *found* the reader may read, filtered on every return, cached or not."""
        rows, metrics = found
        readable = (await self._permitted(rows, principal))[:limit]
        return readable, dataclasses.replace(metrics, total_documents_searched=len(readable))

    async def _cache_keys(
        self, queries: List[str], top_k: int, filters: Dict[str, Any] | None, partition: str
    ) -> List[str | None]:
        """One key per query for this reader, all at one reading of the ACL epoch.

        ``None`` (no cache) for every query when the epoch is not trusted.
        """
        epoch = await trusted_acl_epoch()
        if epoch is None:
            return [None] * len(queries)
        return [self._generate_cache_key(query, top_k, filters, f"{partition}|{epoch}") for query in queries]

    def _generate_cache_key(self, query: str, top_k: int, filters: Dict[str, Any] | None, partition: str = "") -> str:
        """Generate cache key for search results, one per reader."""
        cache_data = {
            "query": query.strip().lower(),
            "top_k": top_k,
            "filters": filters or {},
            "reader": partition,
        }

        cache_string = json.dumps(cache_data, sort_keys=True)
        return hashlib.md5(cache_string.encode(), usedforsecurity=False).hexdigest()

    def _get_cached_result(self, cache_key: str | None) -> Tuple[List[Any], Any] | None:
        """Cached result if unexpired, re-filtered: serving validity depends on the read time (#18820)."""
        if cache_key in self.search_results_cache:
            (results, metrics), timestamp = self.search_results_cache[cache_key]
            if time.time() - timestamp < self.cache_ttl_seconds:
                return servable_unquarantined(results), metrics
            del self.search_results_cache[cache_key]  # expired cache entry
        return None

    def _cache_result(self, cache_key: str | None, result: Tuple[List[Any], Any]):
        """Cache search result with TTL; nothing is stored without a key."""
        if cache_key is None:
            return
        # Implement simple LRU eviction
        if len(self.search_results_cache) >= self.cache_max_size:
            # Remove oldest entry
            oldest_key = min(
                self.search_results_cache.keys(),
                key=lambda k: self.search_results_cache[k][1],
            )
            del self.search_results_cache[oldest_key]

        self.search_results_cache[cache_key] = (result, time.time())
