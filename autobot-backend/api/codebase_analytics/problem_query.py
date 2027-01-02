# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How `/problems` narrows and orders what it reads (#20493), and the list the report and Code Quality count.

The store is asked for all of one source's problem rows, and they are narrowed here, so the
requests of one page share one read (#24627, #24663).
"""

from enum import Enum
from pathlib import Path
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.status_enums import Severity
from utils.file_categorization import FILE_CATEGORY_CODE
from utils.io_executor import run_in_analytics_executor

from .endpoints.shared import checked_files, filter_problems_by_file_existence
from .problem_dedup import dedupe_same_location_problems
from .run_marker import read_rows_as_seen
from .run_status import run_response_fields

logger = get_logger(__name__)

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


def _listed_rows(metadatas, source_root: Path, verdicts: Dict[str, bool]) -> List[Dict]:
    """The stored rows as listed findings: paths the source holds (#2724), one defect once (#20493)."""
    problems = [
        {
            "type": metadata.get("problem_type", "unknown"),
            "severity": metadata.get("severity", "low"),
            "file_path": metadata.get("file_path", ""),
            "file_category": metadata.get("file_category", FILE_CATEGORY_CODE),
            "line_number": metadata.get("line_number"),
            "description": metadata.get("description", ""),
            "suggestion": metadata.get("suggestion", ""),
            "column": metadata.get("column"),
        }
        for metadata in metadatas
    ]
    # #20513: the source's own root, never AutoBot's tree as a stand-in.
    listed = dedupe_same_location_problems(filter_problems_by_file_existence(problems, source_root, verdicts))
    logger.info("%s of %s stored findings are listed", len(listed), len(problems))
    return listed


async def listed_source_problems(collection: Any, source_id: str, source_root: Path) -> List[Dict]:
    """One source's findings from the shared read; a failed read raises."""
    results = await read_rows_as_seen(collection, problem_where(source_id), source_id)
    verdicts = await checked_files(results, source_root)
    return await run_in_analytics_executor(_listed_rows, results.get("metadatas", []), source_root, verdicts)


async def current_source_problems(collection: Any, source_id: str, source_root: Path) -> List[Dict]:
    """:func:`listed_source_problems` for a caller that has not read the run state itself (#24586)."""
    await run_response_fields(source_id)
    return await listed_source_problems(collection, source_id, source_root)
