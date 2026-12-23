# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Search Helper Functions

Issue #381: Extracted from search.py god class refactoring.
Contains utility functions for Redis hash operations and result building.
"""

import json
from typing import Any, Dict, Set

from autobot_shared.redis_utils import decode_redis_value


def decode_redis_hash(fact_data: Dict) -> Dict[str, str]:
    """Decode Redis hash bytes to strings (Issue #315)."""
    decoded = {}
    for k, v in fact_data.items():
        dk = decode_redis_value(k)
        dv = decode_redis_value(v)
        decoded[dk] = dv
    return decoded


def _parse_metadata(raw_metadata: Any) -> Dict[str, Any]:
    """Parse metadata that may be a JSON string or already a dict (#788)."""
    if isinstance(raw_metadata, dict):
        return raw_metadata
    if not raw_metadata:
        return {}
    try:
        return json.loads(raw_metadata)
    except (json.JSONDecodeError, TypeError):
        return {}


def matches_category(decoded: Dict[str, str], category: str | None) -> bool:
    """Check if fact matches category filter (Issue #315)."""
    if not category:
        return True
    metadata = _parse_metadata(decoded.get("metadata", "{}"))
    return metadata.get("category") == category


def score_fact_by_terms(decoded: Dict[str, str], query_terms: Set[str]) -> float:
    """Calculate term match score for a fact (Issue #315)."""
    content = decoded.get("content", "").lower()
    matches = sum(1 for term in query_terms if term in content)
    return matches / len(query_terms) if matches > 0 else 0


def build_search_result(decoded: Dict[str, str], key: bytes, score: float) -> Dict[str, Any]:
    """Build search result dict from decoded fact (Issue #315)."""
    fact_id = key.decode("utf-8").replace("fact:", "") if isinstance(key, bytes) else key.replace("fact:", "")
    metadata = _parse_metadata(decoded.get("metadata", "{}"))

    return {
        "content": decoded.get("content", ""),
        "score": score,
        "metadata": {**metadata, "fact_id": fact_id},
        "node_id": fact_id,
        "doc_id": fact_id,
    }


def extract_search_params(ctx: Any) -> Dict[str, Any]:
    """Flatten a ``SearchContext`` into the keyword dict the search pipeline reads (Issue #398)."""
    return {
        "query": ctx.query_params.query,
        "limit": ctx.query_params.limit,
        "offset": ctx.query_params.offset,
        "tags": ctx.query_params.tags,
        "tags_match_any": ctx.query_params.tags_match_any,
        "exclude_terms": ctx.query_params.exclude_terms,
        "require_terms": ctx.query_params.require_terms,
        "category": ctx.filters.category,
        "created_after": ctx.filters.created_after,
        "created_before": ctx.filters.created_before,
        "exclude_sources": ctx.filters.exclude_sources,
        "verified_only": ctx.filters.verified_only,
        "mode": ctx.options.mode,
        "enable_reranking": ctx.options.enable_reranking,
        "min_score": ctx.options.min_score,
        "enable_query_expansion": ctx.options.enable_query_expansion,
        "enable_relevance_scoring": ctx.options.enable_relevance_scoring,
        "enable_clustering": ctx.options.enable_clustering,
        "track_analytics": ctx.options.track_analytics,
        "session_id": ctx.session_id,
    }


def map_kb_result_to_dict(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Map one raw KB search row to the canonical result shape. Issue #10740.

    Keys: content, source (node_id with doc_id fallback), score, metadata.
    Single-item mapper; callers apply it with a list comprehension.
    """
    return {
        "content": raw.get("content", ""),
        "source": raw.get("node_id", raw.get("doc_id", "")),
        "score": raw.get("score", 0.0),
        "metadata": raw.get("metadata", {}),
    }
