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

from typing import List

from advanced_rag_optimizer import RankedResult
from autobot_shared.logging_manager import get_llm_logger
from knowledge.acl_epoch import principal_scope_key, trusted_acl_epoch
from knowledge.search_filters import KbPrincipal, filter_for_principal, require_kb_principal
from knowledge.tenant_groups import teams_unknown, with_team_groups

logger = get_llm_logger("rag_visibility")

#: A post-filter can only remove results, so each leg asks its source for this multiple of what
#: the caller wants; the top-k then survives the facts the caller may not read.
VISIBILITY_OVERFETCH = 2

#: Key under which a semantic-cache hit keeps the top result's ownership metadata, so the hit
#: can be post-filtered like any other result.
RESULT_METADATA_KEY = "result_metadata"


#: The one partition function lives beside the epoch (``knowledge/acl_epoch.py``); kept under its RAG name.
scope_key = principal_scope_key


async def resolve_reader(principal: KbPrincipal) -> KbPrincipal:
    """A real principal with its teams looked up once, for the cache key and the filter alike (#24137)."""
    return await with_team_groups(require_kb_principal(principal))


async def cache_scope(principal: KbPrincipal) -> str | None:
    """The cache scope key for *principal*, or ``None`` when the epoch cannot be trusted.

    ``None`` means every cache tier is skipped for this search -- read and write alike -- since an
    entry cannot be shown to predate a revocation: the epoch is unreadable, or a KB write's epoch
    bump failed in this process and has not yet succeeded (#20958). The same when the
    principal's teams could not be looked up (#24137).
    """
    epoch = await trusted_acl_epoch()
    principal = await resolve_reader(principal)
    if epoch is None or teams_unknown(principal):
        return None
    return scope_key(principal, epoch)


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
