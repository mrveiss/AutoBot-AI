# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Visibility for RAGService (#16664): who may read a result, and which cache a result may sit in.

``RAGService.advanced_search`` takes a required principal. Every leg that returns KB content
(the optimizer, both fallbacks, the mesh retriever, the docs merge and the three cache tiers)
filters through :func:`filter_ranked`, which is ``knowledge.search_filters.filter_for_principal``
over ``RankedResult`` objects -- there is no second visibility model. The caches are partitioned
by :func:`cache_scope`, which also carries the ACL epoch so a revoked share orphans every entry.
"""

import copy
from typing import List

from advanced_rag_optimizer import RankedResult
from autobot_shared.logging_manager import get_llm_logger
from autobot_shared.partial_search import settle_search, was_degraded
from knowledge.acl_epoch import principal_scope_key, trusted_acl_epoch
from knowledge.identical_passages import VISIBILITY_OVERFETCH  # noqa: F401 -- the legs read it from here
from knowledge.identical_passages import ALSO_IN, one_place_per_text
from knowledge.search_filters import KbPrincipal, filter_for_principal, require_kb_principal

logger = get_llm_logger("rag_visibility")

#: Key under which a semantic-cache hit keeps the top result's ownership metadata, so the hit
#: can be post-filtered like any other result.
RESULT_METADATA_KEY = "result_metadata"


#: The one partition function lives beside the epoch (``knowledge/acl_epoch.py``); kept under its RAG name.
scope_key = principal_scope_key


async def cache_scope(principal: KbPrincipal) -> str | None:
    """The cache scope key for *principal*, or ``None`` when the epoch cannot be trusted.

    ``None`` means every cache tier is skipped for this search -- read and write alike -- since an
    entry cannot be shown to predate a revocation: the epoch is unreadable, or a KB write's epoch
    bump failed in this process and has not yet succeeded (#20958).
    """
    epoch = await trusted_acl_epoch()
    if epoch is None:
        return None
    return scope_key(require_kb_principal(principal), epoch)


async def filter_ranked(results: List[RankedResult], principal: KbPrincipal, ownership_manager) -> List[RankedResult]:
    """The *results* the principal may read, in their original order."""
    wrapped = [
        {"id": (r.metadata or {}).get("fact_id", ""), "metadata": r.metadata or {}, "idx": i}
        for i, r in enumerate(results)
    ]
    kept = await filter_for_principal(wrapped, principal, ownership_manager)
    dropped = len(wrapped) - len(kept)
    if dropped:
        logger.debug("RAG visibility dropped %d/%d result(s)", dropped, len(wrapped))
    return [results[w["idx"]] for w in kept]


def one_place_ranked(results: List[RankedResult], limit: int) -> List[RankedResult]:
    """``one_place_per_text`` over ``RankedResult`` objects (#24060): after :func:`filter_ranked`, as the cut."""
    wrapped = [
        {"content": r.content, "metadata": r.metadata or {}, "id": (r.metadata or {}).get("fact_id", ""), "idx": i}
        for i, r in enumerate(results)
    ]
    kept = []
    for hit in one_place_per_text(wrapped, limit):
        result = results[hit["idx"]]
        if ALSO_IN in hit["metadata"]:
            result = copy.copy(result)  # a copy: the object may sit in a cache; its stamps come with it
            result.metadata = hit["metadata"]
        kept.append(result)
    return settle_search(kept, was_degraded(results) and not was_degraded(kept))
