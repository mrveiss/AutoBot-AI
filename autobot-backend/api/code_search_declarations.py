# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Declaration statistics of one code source (#315; split from ``api/code_search.py``, #24409).

One pass over the index matches every declaration pattern, and one more counts the usages of all names found.
A usage is an indexed line that holds the name as a whole word. Each pattern runs on its own languages only.
"""

import os
import re
from collections import defaultdict
from typing import Any, List, Mapping

from agents.npu_code_search_scan import PatternHit, ScanPattern, count_names, scan_patterns

_MAX_HITS = 1000
_SHOWN_PER_TYPE = 50

_PY = ("python",)
_JS = ("javascript", "typescript", "vue")
_CLASSY = ("java", "cpp", "c", "csharp", "ruby", "php", "swift", "kotlin", "scala")

#: Matched over whole files with ``^`` per line, as ``(languages, regex)``. Group 1 is the name, or the names.
DECLARATION_PATTERNS = {
    "functions": [
        (_PY + ("ruby", "scala"), r"\bdef[ \t]+(\w+)[ \t]*\("),
        (_JS + ("php",), r"\bfunction[ \t]+(\w+)[ \t]*\("),
        (_JS, r"\bconst[ \t]+(\w+)[ \t]*=[ \t]*(?:\([^()\n]{0,200}\)[^=\n]{0,100}|\w+[ \t]*)=>"),
        (_JS, r"\b(\w+)[ \t]*=[ \t]*async[ \t]*\("),
    ],
    "classes": [
        (
            _PY + _JS + _CLASSY,
            r"^[ \t]*(?:export[ \t]+(?:default[ \t]+)?)?"
            r"(?:(?:public|private|protected|internal|static|final|sealed|abstract|open|data)[ \t]+){0,4}"
            r"class[ \t]+(?!extends\b|implements\b)(\w+)",
        ),
        (_JS + _CLASSY, r"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?interface[ \t]+(\w+)"),
        (_JS, r"^[ \t]*(?:export[ \t]+)?type[ \t]+(\w+)[ \t]*(?:<[^>\n]{0,100}>[ \t]*)?="),
    ],
    "imports": [
        (_PY, r"^[ \t]*from[ \t]+[\w.]+[ \t]+import[ \t]+(\([^()]{0,2000}\)|[\w \t,]+)"),
        (_JS, r"^[ \t]*import[ \t]+(?:type[ \t]+)?\{([^{}]{0,2000})\}"),
        (
            _PY + _JS + ("java", "kotlin", "scala", "swift"),
            r"^[ \t]*import[ \t]+(?!type\b)"
            r"(\w+(?:\.\w+){0,20}(?:[ \t]+as[ \t]+\w+)?"
            r"(?:[ \t]*,[ \t]*\w+(?:\.\w+){0,20}(?:[ \t]+as[ \t]+\w+)?){0,50})",
        ),
    ],
    "variables": [
        (
            _PY + _JS + ("ruby",),
            r"^[ \t]*(?!(?:else|try|finally|except|lambda|case|default)\b)([A-Za-z_]\w*)"
            r"(?:[ \t]*:[^=\n]{0,100})?[ \t]+=(?![=>])",
        ),
        (_JS, r"^[ \t]*(?:export[ \t]+)?(?:const|let|var)[ \t]+(\w+)(?:[ \t]*:[^=\n]{0,100})?[ \t]*=(?![=>])"),
    ],
}

_SCANS = {
    f"{kind}:{number}": ScanPattern(re.compile(regex, re.MULTILINE), languages, _MAX_HITS)
    for kind, regexes in DECLARATION_PATTERNS.items()
    for number, (languages, regex) in enumerate(regexes)
}


def _extract_declaration_names(captured: str) -> List[str]:
    """The declared names in one capture: ``a``, ``(a, b as c)`` giving ``a`` and ``c``, ``a.x, b`` giving both."""
    text = re.sub(r"#[^\n]*", "", captured).strip("() \t\r\n")
    return [part.split()[-1].split(".")[0] for part in text.split(",") if part.split()]


def _declaration_stats(hits: List[PatternHit]) -> dict:
    """Definitions per name over one pattern type's hits; single characters are left out."""
    stats: dict = defaultdict(lambda: {"definition_count": 0, "usage_count": 0, "files": set(), "lines": []})
    for hit in hits:
        for name in _extract_declaration_names(hit.captured):
            if len(name) > 1:
                stats[name]["definition_count"] += 1
                stats[name]["files"].add(hit.file_path)
                stats[name]["lines"].append(hit.line_number)
    return stats


def _build_type_results(declaration_stats: dict, pattern_type: str) -> List[dict]:
    """Build result list for a pattern type (Issue #315)."""
    results = [
        {
            "name": name,
            "type": pattern_type[:-1],  # Remove 's' from end
            "definition_count": stats["definition_count"],
            "usage_count": stats["usage_count"],
            "files": list(stats["files"]),
            "reusability_score": min(stats["usage_count"] / max(stats["definition_count"], 1), 10.0),
            "lines": stats["lines"][:10],  # Limit to first 10
        }
        for name, stats in declaration_stats.items()
    ]
    return sorted(results, key=lambda x: x["usage_count"], reverse=True)


def _build_reusability_insights(analysis_results: dict) -> dict:
    """Build reusability insights from analysis results (Issue #315)."""
    all_items = [item for results in analysis_results.values() for item in results]
    return {
        "highly_reusable": [item for item in all_items if item["reusability_score"] > 5][:20],
        "underutilized": [item for item in all_items if item["definition_count"] > 1 and item["usage_count"] < 3][:20],
        "potential_duplicates": [item for item in all_items if item["definition_count"] > 3][:20],
    }


async def analyze_all_declarations(agent: Any, source_id: str, root: str) -> tuple[dict, List[str], dict]:
    """``(all results per pattern type, types whose definition counts hit the cap, file counts)`` under ``root``."""
    scan = await scan_patterns(agent, source_id, _SCANS, root=root)
    stats = {
        kind: _declaration_stats([h for key, hits in scan.hits.items() if key.startswith(f"{kind}:") for h in hits])
        for kind in DECLARATION_PATTERNS
    }
    names = {name for by_name in stats.values() for name in by_name}
    counts = await count_names(agent, source_id, names, root=root)
    for by_name in stats.values():
        for name, entry in by_name.items():
            entry["usage_count"] = counts[name]
    results = {kind: _build_type_results(by_name, kind) for kind, by_name in stats.items()}
    return results, sorted({key.split(":")[0] for key in scan.capped}), scan.files.to_dict()


def name_files_from(analysis_results: Mapping[str, List[dict]], project: str) -> None:
    """Name each declaration's files relative to the project."""
    for results in analysis_results.values():
        for item in results:
            item["files"] = sorted(os.path.relpath(path, project) for path in item["files"])


def build_declarations_summary(
    analysis_results: Mapping[str, List[dict]], capped: List[str], files: dict, root_path: str, source_id: str
) -> dict:
    """The response body of the declarations route: totals from the full lists, the lists themselves cut."""
    total_declarations = sum(len(results) for results in analysis_results.values())
    most_reused = max(
        (item for results in analysis_results.values() for item in results),
        key=lambda x: x["usage_count"],
        default={"name": "None", "usage_count": 0},
    )
    return {
        "summary": {
            "total_declarations": total_declarations,
            "most_reused_declaration": most_reused["name"],
            "max_usage_count": most_reused["usage_count"],
            "analysis_root": root_path,
            "source_id": source_id,
            "pattern_types_analyzed": list(DECLARATION_PATTERNS.keys()),
            "capped_pattern_types": capped,
            "shortened_pattern_types": [k for k, v in analysis_results.items() if len(v) > _SHOWN_PER_TYPE],
            "files": files,
        },
        "declarations_by_type": {k: v[:_SHOWN_PER_TYPE] for k, v in analysis_results.items()},
        "reusability_insights": _build_reusability_insights(analysis_results),
    }
