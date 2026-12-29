# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code search cache: who a cached search was made for, and what is kept of its results (#16654)."""

from typing import Any, Dict, List

from knowledge.acl_epoch import principal_scope_key, trusted_acl_epoch
from knowledge.search_filters import KbPrincipal

#: Search types that never read the knowledge base, so their results are the same for every reader.
_SOURCE_ONLY_TYPES = frozenset({"element", "exact", "regex", "hybrid"})


async def cache_reader(search_type: str, principal: KbPrincipal) -> str | None:
    """The reader's part of a code search cache key, or ``None`` when the search may not be cached.

    A semantic search can fall back to the knowledge base, so it is keyed on the reader and on the KB
    access-control epoch; with no trusted epoch it is not cached.
    """
    if search_type in _SOURCE_ONLY_TYPES:
        return ""
    epoch = await trusted_acl_epoch()
    return None if epoch is None else principal_scope_key(principal, epoch)


def serialize_results(results: List[Any]) -> List[Dict[str, Any]]:
    """Code search results as cached (Issue #398)."""
    return [
        {
            "file_path": r.file_path,
            "content": r.content,
            "line_number": r.line_number,
            "confidence": r.confidence,
            "context_lines": r.context_lines,
            "metadata": r.metadata,
        }
        for r in results
    ]
