# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Fresh Knowledge Base Stats Endpoint - Bypasses All Caching
This creates a completely new knowledge base instance for testing the fixes
"""

import asyncio

from fastapi import APIRouter, Depends, Request

from api.schemas_knowledge import (
    KnowledgeDebugRedisResponse,
    KnowledgeFreshStatsResponse,
    KnowledgeRebuildIndexResponse,
)
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_management.types import DATABASE_MAPPING
from knowledge.vector_membership import vector_count
from knowledge_factory import get_knowledge_base_async

router = APIRouter(
    dependencies=[Depends(check_admin_permission)],
)
logger = get_logger(__name__)


@router.get("/fresh_stats", response_model=KnowledgeFreshStatsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_fresh_knowledge_stats",
    error_code_prefix="KNOWLEDGE_DEBUG",
)
async def get_fresh_knowledge_stats(request: Request = None):
    """Get knowledge base stats from the canonical shared instance (uncached read)"""
    try:
        logger.info("=== Reading fresh stats from the canonical shared knowledge base instance ===")

        # D5 (#18122): the canonical instance, already initialised -- no private KB
        kb = await get_knowledge_base_async()
        if kb is None:
            raise RuntimeError("Knowledge base unavailable (init failed or cooling down)")

        # Get fresh stats
        logger.info("Getting fresh stats...")
        stats = await kb.get_stats()

        logger.info("Fresh stats retrieved: %s", stats)

        # Return in the same format as the regular endpoint
        return {
            "source": "completely_fresh_instance",
            "total_documents": stats.get("total_documents", 0),
            "total_chunks": stats.get("total_chunks", 0),
            "total_facts": stats.get("total_facts", 0),
            "categories": stats.get("categories", []),
            "status": stats.get("status", "unknown"),
            "indexed_documents": stats.get("indexed_documents", 0),
            "vector_index_sync": stats.get("vector_index_sync", False),
            "message": f"Fresh instance stats - {stats.get('status', 'unknown')}",
            "debug_info": {
                "vector_count": stats.get("total_documents", 0),
                "indexed_count": stats.get("indexed_documents", 0),
                "mismatch": (stats.get("total_documents", 0) != stats.get("indexed_documents", 0)),
            },
        }

    except Exception as e:
        logger.error("Error getting fresh KB stats: %s", e)
        import traceback

        traceback.print_exc()
        return {
            "source": "completely_fresh_instance",
            "error": "Internal server error",
            "total_documents": 0,
            "total_chunks": 0,
            "total_facts": 0,
            "categories": [],
            "status": "error",
            "message": "Fresh instance failed",
        }


@router.get("/debug_redis", response_model=KnowledgeDebugRedisResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="debug_redis_connection",
    error_code_prefix="KNOWLEDGE_DEBUG",
)
async def debug_redis_connection():
    """The knowledge Redis connection and the number of vectors the vector store holds.

    Uses DB 1 (knowledge). ``vectors_stored`` is ``null`` when the vector store cannot be reached.
    """
    try:
        # Use canonical Redis utility instead of direct instantiation
        from autobot_shared.redis_client import get_redis_client

        redis_client = get_redis_client(database="knowledge")
        if redis_client is None:
            raise ValueError("Redis client initialization returned None - check Redis configuration")

        # Issue #361 - avoid blocking
        await asyncio.to_thread(redis_client.ping)
        kb = await get_knowledge_base_async()

        return {
            "redis_connection": "successful",
            "database": DATABASE_MAPPING["knowledge"],
            "vectors_stored": None if kb is None else await vector_count(kb),
        }

    except Exception:
        logger.exception("Unexpected error")

        return {"redis_connection": "failed", "error": "Internal server error"}


@router.post("/rebuild_index", response_model=KnowledgeRebuildIndexResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="rebuild_search_index",
    error_code_prefix="KNOWLEDGE_DEBUG",
)
async def rebuild_search_index():
    """Rebuild the search index to sync vectors with search index"""
    try:
        logger.info("=== Rebuilding search index ===")

        kb = await get_knowledge_base_async()
        if kb is None:
            raise RuntimeError("Knowledge base unavailable (init failed or cooling down)")

        # Rebuild index
        result = await kb.rebuild_search_index()

        logger.info("Index rebuild result: %s", result)

        return {
            "operation": "rebuild_search_index",
            "result": result,
            "success": result.get("status") == "success",
        }

    except Exception as e:
        logger.error("Error rebuilding index: %s", e)
        return {
            "operation": "rebuild_search_index",
            "error": "Internal server error",
            "success": False,
        }
