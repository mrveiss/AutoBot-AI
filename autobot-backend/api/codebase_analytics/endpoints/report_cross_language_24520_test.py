# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The report's cross-language section comes from the stored analysis and never stays silent (#24520)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from api.codebase_analytics.endpoints import report, report_cross_language
from utils import cross_language_runs as runs

_ANALYSIS = {
    "scan_timestamp": "2027-01-01T08:30:00+00:00",
    "files_analyzed": {"python": 3, "typescript": 2, "vue": 1, "total": 6},
    "statistics": {"total_patterns": 2, "critical_issues": 1, "high_issues": 0, "medium_issues": 0, "low_issues": 0},
    "dto_mismatches": [
        {"backend_type": "User", "field_name": "age", "mismatch_type": "type_mismatch", "recommendation": "align"}
    ],
    "api_contract_mismatches": [
        {
            "mismatch_type": "missing_endpoint",
            "http_method": "GET",
            "endpoint_path": "/api/gone",
            "frontend_location": {"file_path": "src/a.ts", "line_start": 7},
            "backend_location": None,
        }
    ],
    "validation_duplications": [],
    "pattern_matches": [],
}


async def _text(monkeypatch, *, analysis, problem=None) -> str:
    monkeypatch.setattr(runs, "latest_analysis", AsyncMock(return_value=analysis))
    monkeypatch.setattr(runs, "last_run_problem", AsyncMock(return_value=problem))
    section = await report._get_cross_language_analysis(source_id="A")
    return "\n".join(section.lines)


async def test_a_stored_analysis_is_reported_with_its_date(monkeypatch):
    text = await _text(monkeypatch, analysis=_ANALYSIS)

    assert "Analysis of 2027-01-01T08:30:00+00:00." in text
    assert "`User`" in text and "`src/a.ts:7`" in text
    assert "failed" not in text
    runs.latest_analysis.assert_awaited_once_with("A", strict=True)


async def test_an_incomplete_comparison_is_said(monkeypatch):
    stored = {**_ANALYSIS, "incomplete": ["ChromaDB unavailable: RuntimeError"]}

    text = await _text(monkeypatch, analysis=stored)

    assert "semantic comparison is incomplete:** ChromaDB unavailable: RuntimeError." in text


async def test_no_stored_analysis_is_said(monkeypatch):
    text = await _text(monkeypatch, analysis=None)

    assert "No stored cross-language analysis" in text and "failed" not in text


@pytest.mark.parametrize("earlier", [None, _ANALYSIS])
@pytest.mark.parametrize(
    "problem, said", [("failed", "run failed"), ("unfinished", "run did not finish"), ("timed_out", "run timed out")]
)
async def test_a_last_run_without_a_result_is_said(monkeypatch, earlier, problem, said):
    text = await _text(monkeypatch, analysis=earlier, problem=problem)

    assert said in text
    assert ("earlier run" in text) is (earlier is not None)


@pytest.mark.parametrize("broken", ["last_run_problem", "latest_analysis"])
async def test_an_unreadable_store_is_not_called_an_empty_one(monkeypatch, broken):
    monkeypatch.setattr(runs, "last_run_problem", AsyncMock(return_value=None))
    monkeypatch.setattr(runs, broken, AsyncMock(side_effect=ConnectionError("down")))

    text = "\n".join((await report_cross_language.stored_section("A")).lines)

    assert "could not be read" in text and "No stored" not in text


async def test_a_quick_report_writes_the_section_too(monkeypatch):
    section = report_cross_language.CrossLanguageSection(["## Cross"])
    monkeypatch.setattr(report, "stored_section", AsyncMock(return_value=section))
    flags = dict.fromkeys(("include_bug_prediction", "include_api_analysis", "include_duplicate_analysis"), True)

    analyses = await report._resolve_analyses(
        quick=True,
        include_cross_language_analysis=True,
        include_pattern_analysis=True,
        use_semantic=False,
        source_id="A",
        scan_root=None,
        **flags,
    )

    assert analyses["cross_language"] is section and analyses["duplicate"] is None


def test_a_report_with_no_other_findings_still_says_it():
    section = report_cross_language.CrossLanguageSection(["## Cross", "none stored"])

    assert "none stored" in report._generate_empty_report_with_analyses(None, None, section, None, None)
