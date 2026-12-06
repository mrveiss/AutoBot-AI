# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models for the stored code-analysis routes (#18748).

Moved out of ``code_intelligence_analysis.py``: the no-local-schemas guard keeps ``BaseModel`` subclasses out
of endpoint files, and ``schemas_code.py`` is frozen at its file-size ceiling.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator

from api import code_intelligence_analysis_store as store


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
    """Filenames, as ``compareCode`` sends them; each resolves to its newest stored analysis.

    Inline analyses without a filename are all stored as ``inline``, so ``inline`` names only the newest of
    them; comparing a file with itself would compare that record with itself, so equal names are a 422.
    """

    file1: str = Field(min_length=1, max_length=store.ANALYSIS_MAX_FILENAME_CHARS)
    file2: str = Field(min_length=1, max_length=store.ANALYSIS_MAX_FILENAME_CHARS)

    @model_validator(mode="after")
    def _names_differ(self) -> "AnalysisCompareRequest":
        if self.file1 == self.file2:
            raise ValueError("file1 and file2 must name different files")
        return self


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
