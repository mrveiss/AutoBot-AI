# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code declarations endpoints
"""

import asyncio
from collections import Counter
from typing import Annotated

from fastapi import APIRouter, Query

from api.source_scope import SourceIdQuery, require_source_id
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from utils.io_executor import run_in_analytics_executor

from ..answer_timing import note_rows, timed
from ..run_marker import read_rows_as_seen, seen_run_marker
from ..run_status import with_large_run_state
from ..storage import get_code_collection
from .store_state import index_state, store_unavailable

logger = get_logger(__name__)

router = APIRouter()

#: The most declarations one page can ask for.
DECLARATIONS_PAGE_MAX = 1000


def _declaration_filter(source_id: str) -> dict:
    """The store filter for declarations: function/class rows of ONE source (#20513)."""
    kinds = {"type": {"$in": ["function", "class"]}}
    return {"$and": [kinds, {"source_id": require_source_id(source_id, "declarations query")}]}


def _declaration_from_metadata(metadata: dict) -> dict:
    """One declaration as the panel reads it, from a stored row's metadata."""
    return {
        "name": metadata.get("name", ""),
        "type": metadata.get("type", ""),
        "file_path": metadata.get("file_path", ""),
        "line_number": (int(metadata.get("start_line", 0)) if metadata.get("start_line") else 0),
        "usage_count": 1,
        "is_exported": True,
        "parameters": (metadata.get("parameters", "").split(",") if metadata.get("parameters") else []),
    }


def _line_of(metadata: dict) -> int:
    return int(metadata.get("start_line", 0)) if metadata.get("start_line") else 0


def _declaration_order(metadata: dict) -> tuple:
    """A total order, so a page never repeats or skips a row of the page before it."""
    return (metadata.get("file_path", ""), _line_of(metadata), metadata.get("name", ""), metadata.get("type", ""))


def _ordered_declarations(results) -> tuple:
    """The stored rows of one read in their order, and how many there are of each type."""
    rows = sorted(results.get("metadatas", ()), key=_declaration_order)
    return rows, Counter(row.get("type", "") for row in rows)


async def _query_chromadb_declarations(code_collection, source_id: str) -> tuple:
    """Helper for get_code_declarations (#1088, #1710: per-source filter).

    A store read failure propagates (#17651): it used to be logged and returned
    as an empty list, which the panel could not tell from "nothing declared".

    Returns:
        Tuple of (rows of the read, storage_type_str)
    """
    with timed("read"):
        results = await read_rows_as_seen(code_collection, _declaration_filter(source_id))
    note_rows(len(results.get("metadatas", ())))
    logger.info("Retrieved %s declarations from ChromaDB", len(results.get("metadatas", ())))
    return results, "chromadb"


def _page_of(rows: list, declaration_type: str | None, limit: int | None, offset: int) -> dict:
    """The asked-for declarations, and the offset of the next page (``None``: this is the last)."""
    if declaration_type:
        rows = [row for row in rows if row.get("type") == declaration_type]
    end = len(rows) if limit is None else offset + limit
    page = [_declaration_from_metadata(row) for row in rows[offset:end]]
    return {"declarations": page, "returned_count": len(page), "next_offset": end if end < len(rows) else None}


def _build_declarations_response(
    ordered: tuple, storage_type: str, declaration_type: str | None, limit: int | None, offset: int
) -> dict:
    """The response body; the totals are the source's, whatever part of the list was asked for."""
    rows, counts = ordered
    return {
        **_page_of(rows, declaration_type, limit, offset),
        "total_count": len(rows),
        "functions": counts["function"],
        "classes": counts["class"],
        "variables": counts["variable"],
        "storage_type": storage_type,
    }


@router.get("/declarations")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_code_declarations",
    error_code_prefix="CODEBASE",
)
@with_large_run_state
async def get_code_declarations(
    source_id: SourceIdQuery,
    declaration_type: str | None = None,
    limit: Annotated[int | None, Query(ge=1, le=DECLARATIONS_PAGE_MAX)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Get code declarations (#1710: per-source filtering).

    Without ``limit`` the list is complete. With it, ``next_offset`` asks for the next page; pages
    belong together while ``run_marker`` stays the same.
    """
    code_collection = await asyncio.to_thread(get_code_collection, source_id)
    if not code_collection:
        logger.error("declarations: the code index store could not be opened")
        raise store_unavailable()
    try:
        results, storage_type = await _query_chromadb_declarations(code_collection, source_id)
        with timed("work"):
            ordered = await results.once("declarations", _ordered_declarations)
            body = await run_in_analytics_executor(
                _build_declarations_response, ordered, storage_type, declaration_type, limit, offset
            )
        state = await asyncio.to_thread(index_state, code_collection, source_id, bool(body["total_count"]))
    except Exception as store_error:
        logger.error("declarations: the code index store read failed: %s", store_error)
        raise store_unavailable() from store_error
    return {**body, **state, "run_marker": seen_run_marker(), "source_id": source_id}
