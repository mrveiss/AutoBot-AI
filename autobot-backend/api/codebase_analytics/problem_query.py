# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How `/problems` narrows and orders what it reads (#20493).

The store is asked for all of one source's problem rows, and they are narrowed here, so the
requests of one page share one read (#24627).
"""

from enum import Enum
from typing import Any, Dict, List

from autobot_shared.status_enums import Severity
from utils.chroma_paging import METADATA_PAGE_SIZE, iter_collection_pages

from .problem_dedup import dedupe_same_location_problems

FILE_CATEGORY_FIELD = "file_category"


class ProblemCategory(str, Enum):
    """``code`` and ``test`` select that category; ``all`` applies no filter.

    Rows written before categories existed carry no ``file_category`` and are read as ``code``.
    """

    CODE = "code"
    TEST = "test"
    ALL = "all"


def problem_where(source_id: str | None) -> Dict:
    """Chroma ``where`` for the problem rows of one source.

    Type and category are narrowed after the read (:func:`select_problems`). Rows written before
    categories existed count as ``code``, which a ``where`` could not match.
    """
    clauses: List[Dict] = [{"type": "problem"}]
    if source_id:
        clauses.append({"source_id": source_id})
    return {"$and": clauses} if len(clauses) > 1 else clauses[0]


def select_category(problems: List[Dict], category: str | None) -> List[Dict]:
    """Keep one category's findings; ``None`` and ``all`` keep everything."""
    if not category or category == ProblemCategory.ALL.value:
        return problems
    return [p for p in problems if p.get(FILE_CATEGORY_FIELD, "code") == category]


def select_problems(rows: List[Dict], problem_type: str | None, category: str | None) -> List[Dict]:
    """The stored rows of one ``problem_type`` and category; ``None`` narrows nothing."""
    of_category = select_category(rows, category)
    if not problem_type:
        return of_category
    return [row for row in of_category if row.get("problem_type") == problem_type]


def ordered_problems(problems: List[Dict], problem_type: str | None) -> tuple[List[Dict], List[str]]:
    """The findings as ``/problems`` lists them, one defect once and the worst first, with their types."""
    # #20493. A filtered read keeps the type that was asked for (#21129).
    listed = dedupe_same_location_problems(problems, canonical=not problem_type)
    order = {s.value: i for i, s in enumerate(reversed(Severity.triage_ladder()))}
    listed.sort(key=lambda p: (order.get(p.get("severity", "low"), 3), p.get("file_path", "")))
    return listed, list({p.get("type", "unknown") for p in listed})


async def source_problem_metadatas(collection: Any, source_id: str) -> List[Dict]:
    """Every problem row's metadata for ONE source, read a page at a time (#23426)."""
    where = problem_where(source_id)
    pages = iter_collection_pages(collection.get, page_size=METADATA_PAGE_SIZE, where=where, include=["metadatas"])
    return [meta async for page in pages for meta in page.get("metadatas") or []]
