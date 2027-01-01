# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-type cache clear (``POST /cache/clear/{cache_type}``): each type reaches the canonical cache's own clear.

No second implementation lives here. ``knowledge`` replaces the KB epoch that every retrieval tier keys on
(``knowledge.retrieval_invalidation``, #20958), ``llm`` is ``LLMResponseCache.clear_all`` and ``config`` is
``ConfigRegistry.invalidate_all_processes`` (#22488). A type with no cache behind it is a 400 listing the valid
types, and a clear that did not happen is never reported as success (#19801).
"""

from typing import Awaitable, Callable, Dict

from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from services.audit.outcome import ATTEMPTED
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
    """Drop the config registry cache of every process; values are re-read from Redis/env.

    The count is this process's own: the other processes drop theirs on their next epoch check.
    """
    from config.registry import ConfigRegistry

    cached = ConfigRegistry.cache_size()
    if not await ConfigRegistry.invalidate_all_processes():
        raise HTTPException(
            status_code=503,
            detail="Only the serving API process was cleared: Redis did not take the invalidation, so other "
            "processes keep their cached config until it expires",
        )
    return {"config_entries_cleared": cached}


_CLEARERS: Dict[str, Callable[[], Awaitable[Dict[str, int]]]] = {
    "knowledge": _clear_knowledge,
    "llm": _clear_llm,
    "config": _clear_config,
}


def clear_message(cache_type: str) -> str:
    """Response text for a completed clear, stating the scope where it is narrower than the name suggests."""
    if cache_type != "config":
        return f"Cleared {cache_type} cache"
    from config.registry import EPOCH_CHECK_SECONDS

    return (
        "Cleared config cache (the serving API process at once; every other API and worker process "
        f"within about {EPOCH_CHECK_SECONDS:g} seconds of use)"
    )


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


async def _audit(cache_type: str, actor: str, result: str, details: dict) -> bool:
    """Whether the entry for who cleared which cache type was COMMITTED, on the Redis clear's facility (#17038)."""
    return await audit_log(
        operation=AuditAction.ADMIN_ACTION.value,
        result=result,
        user_id=actor,
        resource=f"backend-cache:{cache_type}",
        details={"action": "cache.clear", "requested": cache_type, **details},
        durable=True,
    )


async def _clear_and_record_outcome(cache_type: str, actor: str, clearer) -> Dict[str, int]:
    """Run *clearer* after the intent row is committed, then commit how it ended; never report an unaudited success."""
    try:
        cleared = await clearer()
    except Exception as exc:
        if not await _audit(cache_type, actor, "failure", {"phase": "completion", "error": type(exc).__name__}):
            logger.error("Cache %s clear failed and its failure outcome was not audited (actor %s)", cache_type, actor)
        raise
    if not await _audit(cache_type, actor, "success", {"phase": "completion", "cleared": cleared}):
        logger.error("Cache %s was cleared by %s but the outcome audit row was not committed", cache_type, actor)
        raise HTTPException(
            status_code=500,
            detail=f"The {cache_type} cache WAS cleared, but its audit outcome was not recorded",
        )
    return cleared


async def clear_type_and_audit(cache_type: str, actor: str) -> Dict[str, int]:
    """Clear *cache_type* via its canonical cache, audited fail-closed; unknown types are a 400 naming valid ones.

    The intent row is committed BEFORE the clear: if it cannot be, nothing is cleared (503). The outcome row is
    committed after; if it cannot be, the response is a 500 saying the clear happened but was not audited (#17038).
    """
    clearer = _CLEARERS.get(cache_type)
    if clearer is None:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown cache type '{cache_type}'. Available: {', '.join(clearable_cache_types())}",
        )
    if not await _audit(cache_type, actor, ATTEMPTED, {"phase": "intent"}):
        logger.error("Cache %s clear by %s refused: the intent audit row was not committed", cache_type, actor)
        raise HTTPException(status_code=503, detail="The cache clear could not be audited, so it did not run")
    cleared = await _clear_and_record_outcome(cache_type, actor, clearer)
    logger.info("Cache type %s cleared by %s: %s", cache_type, actor, cleared)
    return cleared
