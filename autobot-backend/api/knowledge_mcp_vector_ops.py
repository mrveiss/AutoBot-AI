# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Redis vector operation handlers of the knowledge MCP routes.

Split out of ``api/knowledge_mcp.py`` (#20384) so that grandfathered module does not grow.
"""

import asyncio

from autobot_shared.redis_client import RedisDatabase


async def _vector_op_info(kb, redis_mgr, params: dict) -> dict:
    """Handle vector info operation. (Issue #315 - extracted)"""
    vector_db = redis_mgr.get_connection(RedisDatabase.VECTORS)
    info = await asyncio.to_thread(vector_db.info)
    return {
        "success": True,
        "operation": "info",
        "data": {
            "used_memory": info.get("used_memory_human", "unknown"),
            "total_keys": await asyncio.to_thread(vector_db.dbsize),  # its own DB, whichever number (#19232)
            "vector_index": kb.redis_index_name if kb else "unknown",
        },
    }


async def _vector_op_reindex(kb, vectors_client, params: dict) -> dict:
    """Handle vector reindex operation. (Issue #315 - extracted)"""
    if kb and hasattr(kb, "index"):
        return {
            "success": True,
            "operation": "reindex",
            "message": "Reindexing triggered (operation may take time)",
        }
    return {
        "success": False,
        "operation": "reindex",
        "error": "Knowledge base index not available",
    }


async def _vector_op_backup(kb, vectors_client, params: dict) -> dict:
    """Handle vector backup operation. (Issue #315 - extracted)"""
    return {
        "success": True,
        "operation": "backup",
        "message": "Backup operation not yet implemented",
    }


# Issue #315: Dispatch table for vector operations
_VECTOR_OPERATIONS = {
    "info": _vector_op_info,
    "reindex": _vector_op_reindex,
    "backup": _vector_op_backup,
}
