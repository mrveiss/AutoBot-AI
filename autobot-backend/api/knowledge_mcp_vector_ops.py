# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Redis vector operation handlers of the knowledge MCP routes.

Split out of ``api/knowledge_mcp.py`` (#20384) so that grandfathered module does not grow.
"""

import asyncio


async def _vector_op_info(kb, vectors_client, params: dict) -> dict:
    """Handle vector info operation. (Issue #315 - extracted)"""
    info = await asyncio.to_thread(vectors_client.info)
    return {
        "success": True,
        "operation": "info",
        "data": {
            "used_memory": info.get("used_memory_human", "unknown"),
            "total_keys": await asyncio.to_thread(vectors_client.dbsize),  # its own DB, whichever number (#19232)
            "vector_index": kb.redis_index_name if kb else "unknown",
        },
    }


async def _vector_op_reindex(kb, vectors_client, params: dict) -> dict:
    """Handle vector reindex operation: nothing here rebuilds the index, and it says so (#13569)."""
    return {
        "success": False,
        "operation": "reindex",
        "error": "Reindexing is not available through this tool",
    }


async def _vector_op_backup(kb, vectors_client, params: dict) -> dict:
    """Handle vector backup operation: nothing is backed up here, and it says where to do it (#13569)."""
    return {
        "success": False,
        "operation": "backup",
        "error": "Backup is not available through this tool. An administrator can back up the knowledge "
        "base facts with POST /api/knowledge-maintenance/backup",
    }


# Issue #315: Dispatch table for vector operations
_VECTOR_OPERATIONS = {
    "info": _vector_op_info,
    "reindex": _vector_op_reindex,
    "backup": _vector_op_backup,
}
