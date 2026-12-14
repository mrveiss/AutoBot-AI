# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``.secrets.baseline`` carries no ``generated_at`` stamp and sorted entries (#22758).

detect-secrets stamps every rewrite, so two PRs touching the baseline conflict
on that one line. ``pipeline-scripts/normalize_secrets_baseline.py`` is the strip
step after scan and audit; this guard fails when it was skipped.
"""

from __future__ import annotations

import importlib.util
import json

from repo_tests._paths import repo_root

_ROOT = repo_root()
_BASELINE = _ROOT / ".secrets.baseline"
_SCRIPT = _ROOT / "pipeline-scripts" / "normalize_secrets_baseline.py"
_FIX = "python3 pipeline-scripts/normalize_secrets_baseline.py"


def _script():
    spec = importlib.util.spec_from_file_location("_normalize_secrets_baseline_22758", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _clean() -> dict:
    """Placeholder entries, not secrets; two files and two entries in sorted order."""
    entry = lambda h: {"type": "Secret Keyword", "hashed_secret": h, "is_secret": False}  # noqa: E731
    return {
        "version": "1.5.0",
        "results": {"a.py": [entry("aaa"), entry("bbb")], "b.py": [entry("ccc")]},
    }


def test_committed_baseline_is_normalized() -> None:
    baseline = json.loads(_BASELINE.read_text(encoding="utf-8"))
    assert baseline.get("results"), "an empty baseline proves nothing"
    assert _script().normalization_problems(baseline) == [], f"re-run: {_FIX}"


def test_a_planted_stamp_fails() -> None:
    planted = {**_clean(), "generated_at": "2026-01-01T00:00:00Z"}
    assert _script().normalization_problems(planted) == ["carries a generated_at stamp"]


def test_unsorted_entries_fail() -> None:
    planted = _clean()
    planted["results"]["a.py"].reverse()
    assert _script().normalization_problems(planted) == ["results entries are not sorted"]


def test_unsorted_files_fail() -> None:
    planted = _clean()
    planted["results"] = dict(reversed(list(planted["results"].items())))
    assert _script().normalization_problems(planted) == ["results entries are not sorted"]


def test_a_clean_file_passes() -> None:
    assert _script().normalization_problems(_clean()) == []


def test_normalize_removes_the_stamp_and_keeps_every_entry() -> None:
    planted = {**_clean(), "generated_at": "x"}
    planted["results"]["a.py"].reverse()
    fixed = _script().normalize(planted)
    assert "generated_at" not in fixed
    assert fixed == _clean()
