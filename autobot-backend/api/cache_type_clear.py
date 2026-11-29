# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-type cache clear (``POST /cache/clear/{cache_type}``): each type reaches the canonical cache's own clear.

No second implementation lives here. ``knowledge`` replaces the KB epoch that every retrieval tier keys on
(``knowledge.retrieval_invalidation``, #20958), ``llm`` is ``LLMResponseCache.clear_all`` and ``config`` is
``ConfigRegistry.clear_cache``. A type with no cache behind it is a 400 listing the valid types, and a clear that
did not happen is never reported as success (#19801).
"""

from typing import Awaitable, Callable, Dict

from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log

logger = get_logger(__name__)


async def _clear_knowledge() -> Dict[str, int]:
    """Orphan every cached retrieval result (semantic query, exact and topic tiers) by replacing the KB epoch."""
    from knowledge.retrieval_invalidation import invalidate_retrieval_caches

    if not await invalidate_retrieval_caches("admin_cache_clear"):
        raise HTTPException(status_code=503, detail="Retrieval caches were not invalidated: Redis rejected the epoch")
    return {"retrieval_epoch_replaced": 1}


async def _clear_llm() -> Dict[str, int]:
    """Clear the LLM response cache, both the in-process L1 and the Redis L2 entries."""
    from llm_shared.cache import get_llm_cache

    return await get_llm_cache().clear_all()


async def _clear_config() -> Dict[str, int]:
    """Drop the in-process config registry cache of this API process; values are re-read from Redis/env."""
    from config.registry import ConfigRegistry

    cached = len(ConfigRegistry._cache)
    ConfigRegistry.clear_cache()
    return {"config_entries_cleared": cached}


_CLEARERS: Dict[str, Callable[[], Awaitable[Dict[str, int]]]] = {
    "knowledge": _clear_knowledge,
    "llm": _clear_llm,
    "config": _clear_config,
}


def clearable_cache_types() -> list:
    """The cache types the per-type clear accepts."""
    return list(_CLEARERS)


async def _audit(cache_type: str, actor: str, result: str, details: dict) -> None:
    """Record who cleared which cache type, on the facility the Redis cache clear uses (#17038)."""
    await audit_log(
        operation=AuditAction.ADMIN_ACTION.value,
        result=result,
        user_id=actor,
        resource=f"backend-cache:{cache_type}",
        details={"action": "cache.clear", "requested": cache_type, **details},
    )


async def clear_type_and_audit(cache_type: str, actor: str) -> Dict[str, int]:
    """Clear *cache_type* via its canonical cache and audit it; unknown types are a 400 naming the valid ones."""
    clearer = _CLEARERS.get(cache_type)
    if clearer is None:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown cache type '{cache_type}'. Available: {', '.join(clearable_cache_types())}",
        )
    try:
        cleared = await clearer()
    except Exception as exc:
        await _audit(cache_type, actor, "failure", {"error": type(exc).__name__})
        raise
    await _audit(cache_type, actor, "success", {"cleared": cleared})
    logger.info("Cache type %s cleared by %s: %s", cache_type, actor, cleared)
    return cleared
