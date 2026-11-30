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

    try:
        return await get_llm_cache().clear_all()
    except Exception as exc:
        logger.error("LLM cache clear failed: %s", exc)
        raise HTTPException(
            status_code=503, detail="LLM cache was not fully cleared: the Redis L2 clear failed"
        ) from exc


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


# Per-process scope of the config clear is tracked in #22488; the issue number stays out of the API text.
_SCOPE_NOTES = {
    "config": " (serving API process only; other backend processes keep their cached config)",
}


def clear_message(cache_type: str) -> str:
    """Response text for a completed clear, stating the scope where it is narrower than the name suggests."""
    return f"Cleared {cache_type} cache{_SCOPE_NOTES.get(cache_type, '')}"


def llm_cache_status() -> Dict[str, object]:
    """Real state of the LLM response cache for ``GET /cache/stats``: whether it is usable and its L1 occupancy."""
    from llm_shared.cache import get_llm_cache

    try:
        stats = get_llm_cache().get_stats()
    except Exception as exc:
        logger.warning("LLM cache status unavailable: %s", exc)
        return {"active": False}
    return {"active": True, "l1_size": stats["size"], "l1_max_size": stats["max_size"], "hit_rate": stats["hit_rate"]}


def backend_caches_status() -> Dict[str, object]:
    """The ``backend_caches`` block of ``GET /cache/stats``."""
    llm_cache = llm_cache_status()
    return {"config_cache_active": True, "llm_cache_active": llm_cache["active"], "llm_cache": llm_cache}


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
