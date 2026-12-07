# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Analysis history, lookup, delete, trends and compare routes (#18748).

Registered under ``/code-intelligence`` in ``initialization/router_registry/analytics_routers.py``.
The shapes are the ones ``useCodeIntelligence.ts`` already reads. All five are admin-only, like ``POST /analyze``
that fills the store.
"""

from __future__ import annotations

import asyncio
import difflib
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from fastapi import APIRouter, Depends, Path, Query
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from api import code_intelligence_analysis_store as store
from api.schemas_code_analysis import (
    AnalysisCompareRequest,
    AnalysisCompareResponse,
    AnalysisDeleteResponse,
    AnalysisHistoryResponse,
    AnalysisTrendsResponse,
    CodeAnalysisRecord,
)
from auth_middleware import check_admin_permission
from autobot_shared.logging_manager import get_logger
from utils.catalog_http_exceptions import raise_not_found, raise_service_unavailable

logger = get_logger(__name__)

router = APIRouter(dependencies=[Depends(check_admin_permission)])

_ID_PATTERN = r"^[\w.\-]+$"


@contextmanager
def _store_available() -> Iterator[None]:
    """Answer 503 (not 404, 500 or an empty result) when the store cannot be reached, as sibling routes do.

    Covers both no client at all and a command that fails on a connection or timeout error.
    """
    try:
        yield
    except (store.AnalysisStoreUnavailable, RedisConnectionError, RedisTimeoutError):
        raise_service_unavailable("API_0005", "Analysis store unavailable")


@router.get("/history", response_model=AnalysisHistoryResponse)
async def get_analysis_history(limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    """Newest-first stored analyses, from the per-record summaries (the snippet bodies are never loaded)."""
    with _store_available():
        summaries = await store.list_summaries(limit=limit)
    return {"analyses": [_history_entry(s) for s in summaries]}


def _history_entry(summary: dict[str, Any]) -> dict[str, Any]:
    """A summary in the ``CodeAnalysisRecord`` shape the history list reads; ``code`` stays empty."""
    named = summary.get("filename")
    return {
        "id": summary["id"],
        "language": summary.get("language", "python"),
        "filename": None if named == store.INLINE_FILENAME else named,
        "quality_score": summary.get("quality_score", 0.0),
        "metrics": {"maintainability_index": summary.get("maintainability_index", 0.0)},
        "timestamp": summary.get("timestamp", ""),
    }


@router.get("/analysis/{analysis_id}", response_model=CodeAnalysisRecord)
async def get_stored_analysis(analysis_id: str = Path(max_length=128, pattern=_ID_PATTERN)) -> dict[str, Any]:
    with _store_available():
        record = await store.get_analysis(analysis_id)
    if record is None:
        raise_not_found("Analysis", analysis_id)
    return record


@router.delete("/analysis/{analysis_id}", response_model=AnalysisDeleteResponse)
async def delete_stored_analysis(
    analysis_id: str = Path(max_length=128, pattern=_ID_PATTERN),
) -> dict[str, str]:
    with _store_available():
        deleted = await store.delete_analysis(analysis_id)
    if not deleted:
        raise_not_found("Analysis", analysis_id)
    return {"status": "deleted", "id": analysis_id}


@router.get("/trends", response_model=AnalysisTrendsResponse)
async def get_analysis_trends(days: int = Query(30, ge=1, le=365)) -> dict[str, Any]:
    """Per-day mean quality and maintainability, and issue totals, over the last *days* days."""
    since = (datetime.now(tz=timezone.utc) - timedelta(days=days)).timestamp()
    with _store_available():
        summaries = await store.list_summaries(limit=store.ANALYSIS_MAX_RECORDS, since=since)
    return {"trends": build_trends(summaries)}


def build_trends(summaries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group store summaries by the date part of their timestamp, oldest day first."""
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for summary in summaries:
        by_day[str(summary.get("timestamp", ""))[:10]].append(summary)
    return [_day_point(day, rows) for day, rows in sorted(by_day.items()) if day]


def _day_point(day: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(rows)
    return {
        "date": day,
        "quality_score": round(sum(float(r.get("quality_score", 0.0)) for r in rows) / count, 2),
        "health_score": round(sum(float(r.get("maintainability_index", 0.0)) for r in rows) / count, 2),
        "issues_count": sum(int(r.get("issues_count", 0)) for r in rows),
    }


@router.post("/compare", response_model=AnalysisCompareResponse)
async def compare_analyses(request: AnalysisCompareRequest) -> dict[str, Any]:
    """Compare the newest stored analyses of two different filenames.

    Inline analyses sent without a filename are all stored as ``inline``, so ``inline`` resolves to only the
    newest of them; equal ``file1`` and ``file2`` are rejected with 422 rather than compared with themselves.
    """
    with _store_available():
        first = await _resolve_reference(request.file1)
        second = await _resolve_reference(request.file2)
    return await asyncio.to_thread(compare_stored_analyses, request.file1, request.file2, first, second)


async def _resolve_reference(filename: str) -> dict[str, Any]:
    """The newest stored analysis of *filename*; 404 when none exists."""
    record = await store.get_latest_for_file(filename)
    if record is None:
        raise_not_found("Analysis for file", filename)
    return record


def compare_stored_analyses(label1: str, label2: str, first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """Line diff of the two stored snippets, and the quality score movement from the first to the second."""
    cap = store.ANALYSIS_MAX_CODE_CHARS  # bounds the quadratic diff even if a record predates a lowered cap
    old = str(first.get("code", ""))[:cap].splitlines()
    new = str(second.get("code", ""))[:cap].splitlines()
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    added = removed = modified = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            modified += max(i2 - i1, j2 - j1)
    return {
        "file1": label1,
        "file2": label2,
        "similarity_percent": round(matcher.ratio() * 100, 2),
        "differences": {"added_lines": added, "removed_lines": removed, "modified_lines": modified},
        "quality_change": round(float(second.get("quality_score", 0.0)) - float(first.get("quality_score", 0.0)), 2),
    }
