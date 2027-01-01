# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Cache Management API
Provides endpoints for cache monitoring, warming, clearing, and management.
Consolidates all cache-related endpoints (Issue #1286).
"""

import asyncio
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.cache_redis_databases import (
    clear_and_audit,
    get_cache_redis_connection,
    load_config,
    redis_databases,
    save_config,
)
from api.cache_type_clear import backend_caches_status, clear_message, clear_type_and_audit
from api.schemas_system import (
    CacheClearAllResponse,
    CacheClearTypeResponse,
    CacheConfigResponse,
    CacheStatsResponse,
    CacheWarmingRequest,
    CacheWarmupResponse,
    InvalidateCacheResponse,
    RedisClearResponse,
    RedisStatsResponse,
    SemanticCacheConfigUpdate,
    SufficiencyConfigUpdate,
    TopicCacheConfigUpdate,
    WarmCacheResponse,
)
from api.system_health import ComponentHealth, register_health_probe
from auth_middleware import check_admin_permission, get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from type_defs.common import Metadata
from utils.advanced_cache_manager import advanced_cache

logger = get_logger(__name__)
router = APIRouter(tags=["cache_management"])

# Issue #380: Module-level tuple for essential cache data types
_ESSENTIAL_CACHE_DATA_TYPES = ("templates", "system_status", "project_status")


def _process_data_type_stats_results(data_types: List[str], stats_results: list) -> Dict[str, Dict]:
    """Process parallel stats results into a dictionary. (Issue #315 - extracted)"""
    data_type_stats = {}
    for dt, dt_stats in zip(data_types, stats_results):
        if isinstance(dt_stats, Exception):
            logger.error("Error getting stats for %s: %s", dt, dt_stats)
            data_type_stats[dt] = {"error": str(dt_stats)}
        else:
            data_type_stats[dt] = dt_stats
    return data_type_stats


# ── Redis-level endpoints (consolidated from cache.py, Issue #1286) ──


@router.get("/stats", response_model=RedisStatsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_cache_stats",
    error_code_prefix="CACHE_MANAGEMENT",
)
@service_opt_in("slm-cache-proxy")  # the SLM cache page reads this; its proxy checks the SLM admin session first
async def get_cache_stats(_user: dict = Depends(get_current_user)):
    """Get comprehensive cache statistics from all Redis databases."""
    stats = {
        "redis_databases": {},
        "total_redis_keys": 0,
        "backend_caches": backend_caches_status(),
    }

    total_keys = 0
    for db_name, db_number in redis_databases().items():
        try:
            redis_conn = get_cache_redis_connection(db_name)
            db_info = await asyncio.to_thread(redis_conn.info)
            key_count = await asyncio.to_thread(redis_conn.dbsize)
            stats["redis_databases"][db_name] = {
                "database": db_number,
                "key_count": key_count,
                "memory_usage": db_info.get("used_memory_human", "0B"),
                "connected": True,
            }
            total_keys += key_count
        except Exception:
            logger.warning(
                "Could not get stats for Redis database %s (%s): %s",
                db_name,
                db_number,
                "Internal server error",
            )
            stats["redis_databases"][db_name] = {
                "database": db_number,
                "key_count": 0,
                "memory_usage": "0B",
                "connected": False,
                "error": "Internal server error",
            }

    stats["total_redis_keys"] = total_keys
    return {"status": "success", "stats": stats}


@router.post("/redis/clear/{database}", response_model=RedisClearResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_redis_cache",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def clear_redis_cache(
    database: str,
    admin_check: bool = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
):
    """Clear one cache database, or each distinct one once for ``all``; anything else is a 400 (#19497, #19365)."""
    cleared_databases = await clear_and_audit(database, current_user.get("username", "unknown"))
    return {
        "status": "success",
        "message": f"Redis cache cleared for {database}",
        "cleared_databases": cleared_databases,
    }


@router.post("/clear/{cache_type}", response_model=CacheClearTypeResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_cache_type",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def clear_cache_type(
    cache_type: str,
    admin_check: bool = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
):
    """Clear one backend cache type through its canonical cache; the response says what was cleared (#19801)."""
    cleared = await clear_type_and_audit(cache_type, current_user.get("username", "unknown"))
    return {
        "status": "success",
        "message": clear_message(cache_type),
        "cache_type": cache_type,
        "cleared": cleared,
    }


@router.post("/config", response_model=CacheConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="save_cache_config",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def save_cache_config(config_data: Metadata, _admin: bool = Depends(check_admin_permission)):
    """Save cache configuration settings."""
    required_fields = ("defaultTTLMinutes", "settingsTTLMinutes", "autoCleanupEnabled", "maxCacheSizeMB")
    for field in required_fields:
        if field not in config_data:
            raise HTTPException(status_code=400, detail=f"Missing required field: {field}")

    await asyncio.to_thread(save_config, config_data)
    logger.info("Cache configuration saved to Redis")

    return {
        "status": "success",
        "message": "Cache configuration saved successfully",
        "config": config_data,
    }


@router.get("/config", response_model=CacheConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_cache_config",
    error_code_prefix="CACHE_MANAGEMENT",
)
@service_opt_in("slm-cache-proxy")  # the read only, for the same page and proxy; saving stays with an administrator
async def get_cache_config(_admin: bool = Depends(check_admin_permission)):
    """Get current cache configuration."""
    saved = await asyncio.to_thread(load_config)
    if saved is not None:
        return {"status": "success", "config": saved, "source": "redis"}

    default_config = {
        "defaultTTLMinutes": 5,
        "settingsTTLMinutes": 10,
        "autoCleanupEnabled": True,
        "maxCacheSizeMB": 100,
    }
    return {"status": "success", "config": default_config, "source": "default"}


_WARMUP_TYPES = ("templates", "system_status", "project_status")


@router.post("/warmup", response_model=CacheWarmupResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="warmup_caches",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def warmup_caches(admin_check: bool = Depends(check_admin_permission)):
    """Admin-only: warm the caches that have a real strategy (the ones ``POST /cache/warm`` warms).

    Each entry reports whether that cache was actually populated; nothing is simulated (#19801).
    """
    outcomes = await asyncio.gather(*[_warm_data_type(dt) for dt in _WARMUP_TYPES])
    warmed = [{"cache_type": dt, "status": "warmed" if ok else "failed"} for dt, ok in zip(_WARMUP_TYPES, outcomes)]
    failed = [w["cache_type"] for w in warmed if w["status"] == "failed"]
    if len(failed) == len(warmed):
        raise HTTPException(status_code=503, detail=f"Cache warmup failed for: {', '.join(failed)}")
    status = "partial" if failed else "success"
    return {
        "status": status,
        "message": f"Warmed {len(warmed) - len(failed)} of {len(warmed)} caches",
        "warmed_caches": warmed,
    }


# ── Advanced cache management endpoints ──


@router.get("/advanced-stats", response_model=CacheStatsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_advanced_cache_stats",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def get_advanced_cache_stats(
    data_type: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Get cache statistics - global or for specific data type.

    Issue #744: Requires authenticated user.
    """
    try:
        if data_type:
            stats = await advanced_cache.get_stats(data_type)
            return CacheStatsResponse(**stats)

        # Get global stats
        global_stats = await advanced_cache.get_stats()

        # Get individual data type stats (parallelized to avoid N+1)
        if "configured_data_types" not in global_stats:
            global_stats["data_type_stats"] = {}
            return CacheStatsResponse(**global_stats)

        data_types = global_stats["configured_data_types"]
        # Fetch all stats in parallel
        stats_results = await asyncio.gather(
            *[advanced_cache.get_stats(dt) for dt in data_types], return_exceptions=True
        )
        # Build result dict using helper (Issue #315 - reduces nesting)
        global_stats["data_type_stats"] = _process_data_type_stats_results(data_types, stats_results)
        return CacheStatsResponse(**global_stats)

    except Exception as e:
        logger.error("Error getting cache stats: %s", e)
        raise HTTPException(status_code=500, detail="Error getting cache stats")


@router.post("/warm", response_model=WarmCacheResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="warm_cache",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def warm_cache(
    request: CacheWarmingRequest,
    admin_check: bool = Depends(check_admin_permission),
):
    """Warm up cache with commonly accessed data.

    Issue #744: Requires admin authentication.
    """
    try:
        # Issue #614: Fix N+1 pattern - warm all data types in parallel
        results = await asyncio.gather(
            *[_warm_data_type(dt, request.force_refresh) for dt in request.data_types],
            return_exceptions=True,
        )

        warmed_types = []
        failed_types = []
        for data_type, result in zip(request.data_types, results):
            if isinstance(result, Exception):
                logger.error("Error warming cache for %s: %s", data_type, result)
                failed_types.append(data_type)
            elif result:
                warmed_types.append(data_type)
            else:
                failed_types.append(data_type)

        return {
            "success": True,
            "warmed_types": warmed_types,
            "failed_types": failed_types,
            "total_warmed": len(warmed_types),
        }

    except Exception as e:
        logger.error("Error warming cache: %s", e)
        raise HTTPException(status_code=500, detail="Error warming cache")


@router.delete("/invalidate/{data_type}", response_model=InvalidateCacheResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="invalidate_cache",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def invalidate_cache(
    data_type: str,
    key: str = Query("*", description="Key pattern to invalidate (* for all)"),
    user_id: str | None = Query(None, description="User ID for user-scoped data"),
    admin_check: bool = Depends(check_admin_permission),
):
    """Invalidate cache entries.

    Issue #744: Requires admin authentication.
    """
    try:
        deleted_count = await advanced_cache.invalidate(data_type, key, user_id)

        return {
            "success": True,
            "data_type": data_type,
            "key_pattern": key,
            "user_id": user_id,
            "deleted_count": deleted_count,
        }

    except Exception as e:
        logger.error("Error invalidating cache: %s", e)
        raise HTTPException(status_code=500, detail="Error invalidating cache")


@router.post("/clear-all", response_model=CacheClearAllResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_all_cache",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def clear_all_cache(
    admin_check: bool = Depends(check_admin_permission),
):
    """Clear all cache data (use with caution).

    Issue #744: Requires admin authentication.
    """
    try:
        # Get all configured data types
        stats = await advanced_cache.get_stats()
        data_types = stats.get("configured_data_types", [])

        if not data_types:
            return {
                "success": True,
                "message": "No cache data types configured",
                "total_deleted": 0,
            }

        # Issue #614: Fix N+1 pattern - invalidate all data types in parallel
        results = await asyncio.gather(
            *[advanced_cache.invalidate(dt, "*") for dt in data_types],
            return_exceptions=True,
        )

        total_deleted = sum(r for r in results if isinstance(r, int))

        return {
            "success": True,
            "message": "All cache data cleared",
            "total_deleted": total_deleted,
        }

    except Exception as e:
        logger.error("Error clearing cache: %s", e)
        raise HTTPException(status_code=500, detail="Error clearing cache")


async def _warm_templates_cache() -> bool:
    """Warm cache for workflow templates (Issue #372); False when any write fails (#19801)."""
    from workflow_templates import workflow_template_manager

    templates = workflow_template_manager.list_templates()
    template_data = [t.to_summary_dict() for t in templates]
    summary = {"success": True, "templates": template_data, "total": len(template_data)}
    writes = [advanced_cache.set("templates", "list:all", summary)]
    # Issue #614: batch the per-template detail writes instead of one await each
    for template in templates:
        template_detail = workflow_template_manager.get_template(template.id)
        if template_detail:
            payload = {"success": True, "template": template_detail.to_detail_dict()}
            writes.append(advanced_cache.set("templates", f"detail:{template.id}", payload))
    results = await asyncio.gather(*writes, return_exceptions=True)
    failed = sum(1 for r in results if r is not True)
    if failed:
        logger.error("Templates cache warmup: %s of %s writes failed", failed, len(results))
        return False
    logger.info("Warmed cache for %s templates", len(templates))
    return True


async def _warm_system_status_cache() -> bool:
    """Warm cache for system health status."""
    from utils.connection_utils import ConnectionTester

    try:
        # Issue #379: Fetch fast and detailed status in parallel
        fast_status, detailed_status = await asyncio.gather(
            ConnectionTester.get_fast_health_status(),
            ConnectionTester.get_comprehensive_health_status(),
        )
        written = await asyncio.gather(
            advanced_cache.set("health_checks", "health:fast", fast_status),
            advanced_cache.set("health_checks", "health:detailed", detailed_status),
        )
        if not all(written):
            logger.error("System status cache warmup: a cache write failed")
            return False
        logger.info("Warmed cache for system health status")
        return True
    except Exception as e:
        logger.error("Error warming system status cache: %s", e)
        return False


async def _warm_project_status_cache() -> bool:
    """Warm cache for project status."""
    from project_state_manager import get_project_state_manager

    try:
        manager = get_project_state_manager()
        fast_ok = await advanced_cache.set("project_status", "status:fast", manager.get_project_status(use_cache=True))
        detail = manager.get_project_status(use_cache=False)
        detailed_ok = await advanced_cache.set("project_status", "status:detailed", detail)
        if not (fast_ok and detailed_ok):
            logger.error("Project status cache warmup: a cache write failed")
            return False
        logger.info("Warmed cache for project status")
        return True
    except Exception as e:
        logger.error("Error warming project status cache: %s", e)
        return False


async def _warm_data_type(data_type: str, force_refresh: bool = False) -> bool:
    """Warm cache for specific data type"""
    try:
        if data_type == "templates":
            return await _warm_templates_cache()

        if data_type == "system_status":
            return await _warm_system_status_cache()

        if data_type == "project_status":
            return await _warm_project_status_cache()

        logger.warning("No warming strategy defined for data type: %s", data_type)
        return False

    except Exception as e:
        logger.error("Error warming cache for %s: %s", data_type, e)
        return False


@register_health_probe("cache")
async def probe_cache(
    request: Request | None = None,
) -> ComponentHealth:
    """Issue #3333: probe registration for cache-manager health."""
    try:
        stats = await advanced_cache.get_stats()
        if stats.get("status") == "enabled":
            return ComponentHealth(name="cache", status="ok")
        return ComponentHealth(
            name="cache",
            status="degraded",
            detail=str(stats.get("status") or "cache not enabled"),
        )
    except Exception as exc:
        return ComponentHealth(
            name="cache",
            status="down",
            detail=f"probe error: {type(exc).__name__}",
        )


# =========================================================================
# SEMANTIC QUERY CACHE ENDPOINTS (Issue #1372)
# =========================================================================


@router.get("/semantic-cache/stats", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="semantic_cache_stats",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def semantic_cache_stats(
    _user: dict = Depends(get_current_user),
):
    """Get semantic query cache statistics."""
    from services.semantic_query_cache import get_semantic_query_cache

    cache = await get_semantic_query_cache()
    return cache.get_stats()


@router.delete("/semantic-cache/clear", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="semantic_cache_clear",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def semantic_cache_clear(
    _user: dict = Depends(check_admin_permission),
):
    """Clear all semantic query cache entries (admin only)."""
    from services.semantic_query_cache import get_semantic_query_cache

    cache = await get_semantic_query_cache()
    result = await cache.clear()
    return {"status": "cleared", **result}


@router.put("/semantic-cache/config", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="semantic_cache_update_config",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def semantic_cache_update_config(
    update: SemanticCacheConfigUpdate,
    _user: dict = Depends(check_admin_permission),
):
    """Update semantic cache configuration at runtime (admin only)."""
    from services.semantic_query_cache import get_semantic_query_cache

    cache = await get_semantic_query_cache()
    return cache.update_config(
        similarity_threshold=update.similarity_threshold,
        max_collection_size=update.max_collection_size,
        response_ttl=update.response_ttl,
        enabled=update.enabled,
    )


# =========================================================================
# CONTEXT SUFFICIENCY ENDPOINTS (Issue #1374)
# =========================================================================


@router.get("/context-sufficiency/stats", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="context_sufficiency_stats",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def context_sufficiency_stats(
    _user: dict = Depends(get_current_user),
):
    """Get context sufficiency evaluator statistics."""
    from services.context_sufficiency import get_context_sufficiency_evaluator

    evaluator = get_context_sufficiency_evaluator()
    return evaluator.get_stats()


@router.put("/context-sufficiency/config", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="context_sufficiency_update_config",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def context_sufficiency_update_config(
    update: SufficiencyConfigUpdate,
    _user: dict = Depends(check_admin_permission),
):
    """Update context sufficiency config at runtime (admin only)."""
    from services.context_sufficiency import get_context_sufficiency_evaluator

    evaluator = get_context_sufficiency_evaluator()
    kwargs = {k: v for k, v in update.model_dump().items() if v is not None}
    return evaluator.update_config(**kwargs)


# ---------------------------------------------------------------------------
# Topic Retrieval Cache endpoints (Issue #1376)
# ---------------------------------------------------------------------------


@router.get("/topic-cache/stats", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="topic_cache_stats",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def topic_cache_stats(
    _user: dict = Depends(get_current_user),
):
    """Get topic retrieval cache statistics."""
    from services.topic_retrieval_cache import get_topic_retrieval_cache

    cache = await get_topic_retrieval_cache()
    return cache.get_stats()


@router.put("/topic-cache/config", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="topic_cache_update_config",
    error_code_prefix="CACHE_MANAGEMENT",
)
async def topic_cache_update_config(
    update: TopicCacheConfigUpdate,
    _user: dict = Depends(check_admin_permission),
):
    """Update topic cache config at runtime (admin only)."""
    from services.topic_retrieval_cache import get_topic_retrieval_cache

    cache = await get_topic_retrieval_cache()
    kwargs = {k: v for k, v in update.model_dump().items() if v is not None}
    return cache.update_config(**kwargs)


# Startup cache warming function
async def warm_startup_cache():
    """Warm essential cache data during application startup (Issue #380: use module constant)"""
    try:
        logger.info("Starting cache warming during application startup")

        # Issue #614: Fix N+1 pattern - warm all essential data types in parallel
        results = await asyncio.gather(
            *[_warm_data_type(dt) for dt in _ESSENTIAL_CACHE_DATA_TYPES],
            return_exceptions=True,
        )

        warmed_count = 0
        for data_type, result in zip(_ESSENTIAL_CACHE_DATA_TYPES, results):
            if isinstance(result, Exception):
                logger.error("Error warming %s during startup: %s", data_type, result)
            elif result:
                warmed_count += 1
                logger.info("Successfully warmed cache for %s", data_type)
            else:
                logger.warning("Failed to warm cache for %s", data_type)

        logger.info(
            f"Startup cache warming completed: " f"{warmed_count}/{len(_ESSENTIAL_CACHE_DATA_TYPES)} data types warmed"
        )
        return warmed_count

    except Exception as e:
        logger.error("Error during startup cache warming: %s", e)
        return 0
