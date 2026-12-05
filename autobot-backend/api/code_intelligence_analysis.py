# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Analysis history, lookup, delete, trends and compare routes (#18748).

Mounted on the ``/code-intelligence`` router by ``code_intelligence``; the shapes are the ones
``useCodeIntelligence.ts`` already reads. All five are admin-only, like ``POST /analyze`` that fills the store.
"""

from __future__ import annotations

import difflib
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field

from api import code_intelligence_analysis_store as store
from auth_middleware import check_admin_permission
from autobot_shared.logging_manager import get_logger
from utils.catalog_http_exceptions import raise_not_found

logger = get_logger(__name__)

router = APIRouter(dependencies=[Depends(check_admin_permission)])

_ID_PATTERN = r"^[\w.\-]+$"
_REF_MAX = 256


class CodeAnalysisRecord(BaseModel):
    """One stored analysis; the frontend ``CodeAnalysisResult``."""

    id: str
    code: str = ""
    language: str = "python"
    filename: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    quality_score: float = 0.0
    issues: list[dict[str, Any]] = Field(default_factory=list)
    suggestions: list[dict[str, Any]] = Field(default_factory=list)
    timestamp: str = ""


class AnalysisHistoryResponse(BaseModel):
    analyses: list[CodeAnalysisRecord]


class AnalysisTrendPoint(BaseModel):
    date: str
    quality_score: float
    health_score: float
    issues_count: int


class AnalysisTrendsResponse(BaseModel):
    trends: list[AnalysisTrendPoint]


class AnalysisDeleteResponse(BaseModel):
    status: str
    id: str


class AnalysisCompareRequest(BaseModel):
    """Filenames, as ``compareCode`` sends them; each resolves to its newest stored analysis."""

    file1: str = Field(min_length=1, max_length=_REF_MAX)
    file2: str = Field(min_length=1, max_length=_REF_MAX)


class AnalysisCompareDifferences(BaseModel):
    added_lines: int
    removed_lines: int
    modified_lines: int


class AnalysisCompareResponse(BaseModel):
    file1: str
    file2: str
    similarity_percent: float
    differences: AnalysisCompareDifferences
    quality_change: float


@router.get("/history", response_model=AnalysisHistoryResponse)
async def get_analysis_history(limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    """Newest-first stored analyses."""
    return {"analyses": await store.list_analyses(limit=limit)}


@router.get("/analysis/{analysis_id}", response_model=CodeAnalysisRecord)
async def get_stored_analysis(analysis_id: str = Path(max_length=128, pattern=_ID_PATTERN)) -> dict[str, Any]:
    record = await store.get_analysis(analysis_id)
    if record is None:
        raise_not_found("Analysis", analysis_id)
    return record


@router.delete("/analysis/{analysis_id}", response_model=AnalysisDeleteResponse)
async def delete_stored_analysis(
    analysis_id: str = Path(max_length=128, pattern=_ID_PATTERN),
) -> dict[str, str]:
    if not await store.delete_analysis(analysis_id):
        raise_not_found("Analysis", analysis_id)
    return {"status": "deleted", "id": analysis_id}


@router.get("/trends", response_model=AnalysisTrendsResponse)
async def get_analysis_trends(days: int = Query(30, ge=1, le=365)) -> dict[str, Any]:
    """Per-day mean quality and maintainability, and issue totals, over the last *days* days."""
    since = (datetime.now(tz=timezone.utc) - timedelta(days=days)).timestamp()
    records = await store.list_analyses(limit=store.ANALYSIS_MAX_RECORDS, since=since)
    return {"trends": build_trends(records)}


def build_trends(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group *records* by the date part of their timestamp, oldest day first."""
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_day[str(record.get("timestamp", ""))[:10]].append(record)
    return [_day_point(day, rows) for day, rows in sorted(by_day.items()) if day]


def _day_point(day: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(rows)
    maintain = [float((r.get("metrics") or {}).get("maintainability_index", 0.0)) for r in rows]
    return {
        "date": day,
        "quality_score": round(sum(float(r.get("quality_score", 0.0)) for r in rows) / count, 2),
        "health_score": round(sum(maintain) / count, 2),
        "issues_count": sum(len(r.get("issues") or []) for r in rows),
    }


@router.post("/compare", response_model=AnalysisCompareResponse)
async def compare_analyses(request: AnalysisCompareRequest) -> dict[str, Any]:
    first = await _resolve_reference(request.file1)
    second = await _resolve_reference(request.file2)
    return compare_stored_analyses(request.file1, request.file2, first, second)


async def _resolve_reference(filename: str) -> dict[str, Any]:
    """The newest stored analysis of *filename*; 404 when none exists."""
    records = await store.list_analyses(limit=store.ANALYSIS_MAX_RECORDS)
    record = next((r for r in records if r.get("filename") == filename), None)
    if record is None:
        raise_not_found("Analysis for file", filename)
    return record


def compare_stored_analyses(
    label1: str, label2: str, first: dict[str, Any], second: dict[str, Any]
) -> dict[str, Any]:
    """Line diff of the two stored snippets, and the quality score movement from the first to the second."""
    old, new = str(first.get("code", "")).splitlines(), str(second.get("code", "")).splitlines()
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
