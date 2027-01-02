# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cross-language section of the codebase report (#24520).

The analysis is a background task (#22612). The report reads what its last successful run stored; it
runs nothing. A run that recorded errors is never stored as a result, it counts as failed. The section
is always written, so that "no stored analysis" cannot read as "nothing found".
"""

from dataclasses import dataclass
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from utils import cross_language_runs as runs

logger = get_logger(__name__)

_NONE_STORED = (
    "No stored cross-language analysis for this source: none has succeeded, or the last one is no longer "
    "kept. Nothing is said here about mismatches; run the analysis on the Cross-Language panel."
)
_PROBLEMS = {
    "failed": "**The last cross-language analysis run failed.** Its cause is in the server log.",
    "timed_out": "**The last cross-language analysis run timed out.** It reached its time limit.",
    "unfinished": "**The last cross-language analysis run did not finish.** It was stopped or lost.",
}
_UNREADABLE = "The stored cross-language analysis could not be read. Nothing is said here about mismatches."


@dataclass(frozen=True)
class CrossLanguageSection:
    """The section's markdown, and how many patterns the analysis behind it found (0 when there is none)."""

    lines: List[str]
    total_patterns: int = 0


def _where(location: "Dict[str, Any] | None", unknown: str) -> str:
    return f"`{location['file_path']}:{location['line_start']}`" if location else unknown


def _table(title: str, note: str, header: str, rows: List[str], limit: int) -> List[str]:
    """One findings table, cut at *limit* rows with the rest counted; nothing when there are no rows."""
    if not rows:
        return []
    columns = header.count("|") - 1
    more = [f"| ... | *{len(rows) - limit} more* |" + " |" * (columns - 2)] if len(rows) > limit else []
    divider = "|" + "------|" * columns
    return [title, "", f"> {note}", "", header, divider, *rows[:limit], *more, ""]


def _overview(analysis: Dict[str, Any]) -> List[str]:
    files, statistics = analysis["files_analyzed"], analysis["statistics"]
    metrics = (
        ("Python Files", files["python"]),
        ("TypeScript Files", files["typescript"]),
        ("Vue Files", files["vue"]),
        ("Total Files", files["total"]),
        ("Patterns Detected", statistics["total_patterns"]),
        ("DTO Mismatches", len(analysis["dto_mismatches"])),
        ("API Mismatches", len(analysis["api_contract_mismatches"])),
        ("Validation Duplications", len(analysis["validation_duplications"])),
        ("Semantic Matches", len(analysis["pattern_matches"])),
    )
    return (
        ["### Overview", "", "| Metric | Value |", "|--------|-------|"]
        + [f"| {name} | {value} |" for name, value in metrics]
        + [""]
    )


def _dto_mismatches(analysis: Dict[str, Any]) -> List[str]:
    rows = [
        f"| `{m['backend_type']}` | `{m['field_name']}` | {m['mismatch_type']} | {m['recommendation'][:50]}... |"
        for m in analysis["dto_mismatches"]
    ]
    return _table(
        "### 🔴 DTO/Type Mismatches",
        "Fields or types that differ between Python models and TypeScript interfaces.",
        "| Type | Field | Mismatch | Recommendation |",
        rows,
        15,
    )


def _api_mismatches(analysis: Dict[str, Any]) -> List[str]:
    kinds = (
        ("missing_endpoint", "frontend_location", "#### Missing Endpoints (Called but not defined)",
         "Frontend calls endpoints that don't exist in the backend.", "Called From"),
        ("orphaned_endpoint", "backend_location", "#### Orphaned Endpoints (Defined but not called)",
         "Backend endpoints with no frontend usage.", "Defined In"),
    )  # fmt: skip
    lines = []
    for kind, side, title, note, column in kinds:
        rows = [
            f"| {m['http_method']} | `{m['endpoint_path']}` | {_where(m[side], 'Unknown')} |"
            for m in analysis["api_contract_mismatches"]
            if m["mismatch_type"] == kind
        ]
        lines.extend(_table(title, note, f"| Method | Path | {column} |", rows, 10))
    return ["### 🟠 API Contract Mismatches", "", *lines] if analysis["api_contract_mismatches"] else []


def _validation_duplications(analysis: Dict[str, Any]) -> List[str]:
    rows = [
        f"| {v['validation_type']} | {_where(v['python_location'], 'N/A')} "
        f"| {_where(v['typescript_location'], 'N/A')} |"
        for v in analysis["validation_duplications"]
    ]
    lines = _table(
        "### 🟡 Validation Logic Duplications",
        "Same validation rules implemented in both Python and TypeScript.",
        "| Validation Type | Python Location | TypeScript Location |",
        rows,
        10,
    )
    advice = (
        "**Recommendation:** Consider using a shared validation schema (e.g., JSON Schema, Zod) to ensure consistency."
    )
    return [*lines, advice, ""] if lines else []


def _semantic_matches(analysis: Dict[str, Any]) -> List[str]:
    rows = []
    for match in analysis["pattern_matches"]:
        if match["similarity_score"] < 0.8:
            continue
        names = match.get("metadata") or {}
        rows.append(
            f"| {match['similarity_score']:.0%} | `{names.get('python_name', 'Unknown')}` "
            f"| `{names.get('typescript_name', 'Unknown')}` |"
        )
    lines = _table(
        "### 🔵 Semantic Pattern Matches",
        "Similar code patterns detected across Python and TypeScript using AI embeddings.",
        "| Similarity | Python Pattern | TypeScript Pattern |",
        rows,
        10,
    )
    note = "**Note:** High semantic similarity may indicate duplicated business logic that could be consolidated."
    return [*lines, note, ""] if lines else []


def _severity_summary(statistics: Dict[str, Any]) -> List[str]:
    if not (statistics["critical_issues"] or statistics["high_issues"]):
        return []
    return [
        "### Issue Summary",
        "",
        f"- 🔴 **Critical Issues:** {statistics['critical_issues']}",
        f"- 🟠 **High Issues:** {statistics['high_issues']}",
        f"- 🟡 **Medium Issues:** {statistics['medium_issues']}",
        f"- 🟢 **Low Issues:** {statistics['low_issues']}",
        "",
    ]


def _findings(analysis: Dict[str, Any]) -> List[str]:
    parts = (_overview, _dto_mismatches, _api_mismatches, _validation_duplications, _semantic_matches)
    lines = [line for part in parts for line in part(analysis)]
    return lines + _severity_summary(analysis["statistics"])


def _incomplete_note(reasons: List[str]) -> str:
    return f" **The semantic comparison is incomplete:** {'; '.join(reasons)}." if reasons else ""


def _section(body: List[str], total_patterns: int = 0) -> CrossLanguageSection:
    head = [
        "## 🌐 Cross-Language Pattern Analysis",
        "",
        "> **Analysis of patterns across Python (backend) and TypeScript/Vue (frontend).**",
        "",
    ]
    return CrossLanguageSection(head + body + ["---", ""], total_patterns)


async def stored_section(source_id: str) -> CrossLanguageSection:
    """The section for *source_id*'s last successful analysis, dated, or a sentence saying there is none."""
    try:
        problem = _PROBLEMS.get(await runs.last_run_problem(source_id))
        analysis = await runs.latest_analysis(source_id, strict=True)
        if analysis is None:
            return _section([problem or _NONE_STORED, ""])
        dated = f"Analysis of {analysis['scan_timestamp']}."
        dated += _incomplete_note(analysis.get("incomplete") or [])
        notice = [problem + " The results below are from an earlier run.", ""] if problem else []
        return _section([*notice, dated, "", *_findings(analysis)], analysis["statistics"]["total_patterns"])
    except Exception as exc:
        logger.error("Cross-language section of the report not read: %s", type(exc).__name__)
        return _section([_UNREADABLE, ""])
