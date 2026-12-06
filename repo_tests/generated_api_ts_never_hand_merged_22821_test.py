# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A generated api.ts is never hand-merged (#22821).

``.gitattributes`` gives both files the built-in ``-merge`` (binary merge): a conflict leaves no markers
and the path unmerged, so the merger must regenerate. ``verify-generated-types`` names marker-bearing
files before any compile or regenerate step.
"""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

_API_TS = (
    "autobot-frontend/src/types/generated/api.ts",
    "autobot-slm-frontend/src/types/generated/api.ts",
)
_GATE = ".github/workflows/_gate-generated-types.yml"
_JOBS = {"verify-types-run": _API_TS[0], "verify-generated-types-slm": _API_TS[1]}


def _attributes() -> dict[str, list[str]]:
    rules: dict[str, list[str]] = {}
    for line in (repo_root() / ".gitattributes").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if parts and not parts[0].startswith("#"):
            rules[parts[0]] = parts[1:]
    return rules


def test_both_generated_api_ts_files_use_the_binary_merge() -> None:
    rules = _attributes()
    for path in _API_TS:
        assert "-merge" in rules.get(path, []), f"{path} lost `-merge` in .gitattributes: a conflict would get markers"
        assert not any(a.startswith("merge=") for a in rules[path]), f"{path}: a merge= driver silently resolves"


def test_the_gate_names_conflict_markers_before_any_regenerate_step() -> None:
    jobs = yaml.safe_load((repo_root() / _GATE).read_text(encoding="utf-8"))["jobs"]
    for job, path in _JOBS.items():
        steps = jobs[job]["steps"]
        marker = next(i for i, s in enumerate(steps) if "conflict markers" in s.get("name", ""))
        assert path in steps[marker]["run"] and "stale generated api.ts" in steps[marker]["run"]
        assert "gen:types" in steps[marker]["run"]
        first_work = next(i for i, s in enumerate(steps) if "setup-python" in str(s.get("uses", "")))
        assert marker < first_work, f"{job}: the marker check must run before the toolchain setup"
