# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which files a bug prediction covered, and how its answers and stored history say so (#24591).

``total_files`` is every matching file, ``analyzed_files`` the ones analysed, as in
``code_intelligence/bug_predictor.py``.  Without a pattern the matching files are the source's
code files, as the codebase index knows them (``utils.file_categorization``), and without a
limit all of them are analysed.  A stored history entry says which files it was made from.
"""

from __future__ import annotations

from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any

from api.analytics_bug_prediction_scope import check_include_pattern, contained_files
from autobot_shared.logging_manager import get_logger
from utils.file_categorization import is_code_file

logger = get_logger(__name__)

#: ``file_set`` of a history entry made from the code files; with a pattern it is the pattern.
CODE_FILE_SET = "code"


def _matching(root: Path, include_pattern: str | None):
    if include_pattern is None:
        return (path for path in root.rglob("*") if is_code_file(path) and path.is_file())
    return root.rglob(include_pattern)


def find_files(root: Path, include_pattern: str | None = None, limit: int | None = None) -> tuple[list[Path], int]:
    """The matching files under ``root`` (the first ``limit``, if one is given), and how many match in all."""
    if include_pattern is not None:
        check_include_pattern(include_pattern)  # outside the try: a bad pattern must not be swallowed
    try:
        if root.is_dir():
            matches = contained_files(root, _matching(root, include_pattern))
            files = list(islice(matches, limit))
            return files, len(files) + sum(1 for _ in matches)
    except Exception as e:
        logger.debug("Path traversal error: %s", e)
    return [], 0


def no_files_message(include_pattern: str | None) -> str:
    """What an answer says when the source holds nothing to analyse."""
    if include_pattern is None:
        return "No code files found in the source"
    return f"No files matching '{include_pattern}' found in the source"


def coverage(analyzed: int, total: int) -> dict[str, Any]:
    """The counts an answer carries; ``partial`` says that not every matching file was analysed."""
    return {"total_files": total, "analyzed_files": analyzed, "partial": analyzed < total}


def prediction_snapshot(
    timestamp: datetime,
    total_files: int,
    analyzed_count: int,
    high_risk_count: int,
    risk_distribution: dict[str, int],
    avg_risk: float,
    file_set: str = CODE_FILE_SET,
) -> dict[str, Any]:
    """One entry of the stored history."""
    return {
        "timestamp": timestamp.isoformat(),
        "total_files": total_files,
        "analyzed_files": analyzed_count,
        "file_set": file_set,
        "high_risk_count": high_risk_count,
        "risk_distribution": risk_distribution,
        "average_risk_score": round(avg_risk, 2),
        "critical_count": risk_distribution.get("critical", 0),
        "high_count": risk_distribution.get("high", 0),
        "medium_count": risk_distribution.get("medium", 0),
        "low_count": risk_distribution.get("low", 0),
        "minimal_count": risk_distribution.get("minimal", 0),
    }


def _file_counts(snapshot: dict[str, Any]) -> dict[str, Any]:
    """An older entry has no ``analyzed_files``: its ``total_files`` counted the analysed files only.

    The stored entry stays as it is; how many files matched then is not known.
    """
    if "analyzed_files" in snapshot:
        return {"total_files": snapshot.get("total_files", 0), "analyzed_files": snapshot["analyzed_files"]}
    return {"total_files": None, "analyzed_files": snapshot.get("total_files", 0)}


def trend_data_points(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The time series of the trends answer."""
    return [
        {
            "timestamp": entry.get("timestamp"),
            "average_risk": entry.get("average_risk_score", 0),
            "high_risk_count": entry.get("high_risk_count", 0),
            "file_set": entry.get("file_set"),
            **_file_counts(entry),
        }
        for entry in history
    ]


def _is_partial(entry: dict[str, Any]) -> bool:
    if not entry.get("history_read", True):
        return True
    return "analyzed_files" in entry and entry["analyzed_files"] < entry.get("total_files", 0)


def comparable_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries a trend can compare: complete runs over the same files as the newest complete one.

    A run that stopped at a limit, lost a file or did not get the Git history says nothing about the
    source as a whole.  An entry from before ``file_set`` was stored says nothing about its files, so
    it is compared only with other such entries.
    """
    complete = [entry for entry in history if not _is_partial(entry)]
    if not complete:
        return complete
    newest = complete[-1].get("file_set")
    return [entry for entry in complete if entry.get("file_set") == newest]
