# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code declarations endpoints
"""

import asyncio
import hashlib
from collections import Counter
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Query

from api.source_scope import SourceIdQuery, require_source_id
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from utils.chroma_shared_read import drop_kept_rows
from utils.io_executor import run_in_analytics_executor

from ..answer_timing import note_rows, timed
from ..run_marker import read_rows_as_seen, seen_run_marker, worked_out_as_seen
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


def _declaration_order(pair: tuple) -> tuple:
    """A total order over ``(id, metadata)``, so a page never repeats or skips a row of the page before it."""
    row_id, row = pair
    return (row.get("file_path", ""), _line_of(row), row.get("name", ""), row.get("type", ""), row_id)


@dataclass(frozen=True)
class _Order:
    """What paging needs of one read: the ids in list order, per type, and a stamp of that order."""

    ids: dict
    counts: Counter
    stamp: str


def _stamp_of(ids: list) -> str:
    """Changes when the list of rows does, and is the same in every process for the same rows."""
    return hashlib.sha1("\n".join(ids).encode(), usedforsecurity=False).hexdigest()[:12]


def _ordered_declarations(results) -> tuple:
    """The stored rows of one read as ``(id, metadata)`` in list order, and the order that keeps them."""
    pairs = sorted(zip(results.get("ids", ()), results.get("metadatas", ())), key=_declaration_order)
    ids: dict = {None: [row_id for row_id, _row in pairs]}
    for row_id, row in pairs:
        ids.setdefault(row.get("type", ""), []).append(row_id)
    counts = Counter(row.get("type", "") for _row_id, row in pairs)
    return [row for _row_id, row in pairs], _Order(ids, counts, _stamp_of(ids[None]))


def _order_of(results) -> _Order:
    return _ordered_declarations(results)[1]


def _rows_by_id(code_collection, ids: list) -> list | None:
    """The metadata of ``ids`` in that order, or ``None`` when the store no longer holds one of them."""
    if not ids:
        return []
    got = code_collection.get(ids=ids, include=["metadatas"])
    found = dict(zip(got.get("ids", []), got.get("metadatas", [])))
    return [found[row_id] for row_id in ids] if all(row_id in found for row_id in ids) else None


def _body(page: list, order: _Order, next_offset: int | None) -> dict:
    """The response body; the totals are the source's, whatever part of the list was asked for."""
    declarations = [_declaration_from_metadata(row) for row in page]
    return {
        "declarations": declarations,
        "returned_count": len(declarations),
        "next_offset": next_offset,
        "total_count": len(order.ids[None]),
        "functions": order.counts["function"],
        "classes": order.counts["class"],
        "variables": order.counts["variable"],
        "storage_type": "chromadb",
    }


def _complete_body(ordered: tuple, declaration_type: str | None, offset: int) -> tuple:
    """The list without a ``limit``, from the rows of the read."""
    rows, order = ordered
    if declaration_type:
        rows = [row for row in rows if row.get("type") == declaration_type]
    return _body(rows[offset:], order, None), order.stamp


async def _complete_list(code_collection, source_id: str, declaration_type: str | None, offset: int) -> tuple:
    """``(body, stamp)`` of the complete list (#1088, #1710: per-source filter).

    A store read failure propagates (#17651): an empty list would read as "nothing declared".
    """
    with timed("read"):
        # No source id: these rows are too many to keep, and would push the findings out of their slot.
        results = await read_rows_as_seen(code_collection, _declaration_filter(source_id))
    note_rows(len(results.get("metadatas", ())))
    with timed("work"):
        ordered = await results.once("declarations", _ordered_declarations)
        return await run_in_analytics_executor(_complete_body, ordered, declaration_type, offset)


async def _one_page(
    code_collection, source_id: str, declaration_type: str | None, limit: int, offset: int
) -> tuple | None:
    """``(body, stamp)`` of one page, reading only its rows while the order is kept; ``None``: rows are gone."""
    with timed("read"):
        where = _declaration_filter(source_id)
        order = await worked_out_as_seen(code_collection, where, source_id, _order_of)
        ids = order.ids.get(declaration_type or None, [])
        end = offset + limit
        page = await run_in_analytics_executor(_rows_by_id, code_collection, ids[offset:end])
    if page is None:
        return None
    note_rows(len(order.ids[None]))
    with timed("work"):
        body = await run_in_analytics_executor(_body, page, order, end if end < len(ids) else None)
    return body, order.stamp


async def _declarations_of(
    code_collection, source_id: str, declaration_type: str | None, limit: int | None, offset: int
) -> tuple:
    """``(body, stamp)``: the complete list without ``limit``, else one page of it.

    A row of the kept order that the store no longer returns is a change: what is kept for the
    source is dropped and the store read again, so the stamp is a new one. No page is shortened.
    """
    if limit is None:
        return await _complete_list(code_collection, source_id, declaration_type, offset)
    for _attempt in range(2):
        answer = await _one_page(code_collection, source_id, declaration_type, limit, offset)
        if answer is not None:
            return answer
        drop_kept_rows(source_id)
    raise RuntimeError("the declaration rows changed while a page of them was read")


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
        body, stamp = await _declarations_of(code_collection, source_id, declaration_type, limit, offset)
        state = await asyncio.to_thread(index_state, code_collection, source_id, bool(body["total_count"]))
    except Exception as store_error:
        logger.error("declarations: the code index store read failed: %s", store_error)
        raise store_unavailable() from store_error
    return {**body, **state, "run_marker": f"{seen_run_marker()}:{stamp}", "source_id": source_id}
