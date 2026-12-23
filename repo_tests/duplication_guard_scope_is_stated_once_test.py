# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The duplication guard states each scope's trees once (#23125, ported from #17377).

`duplication-guard.yml` used to name every scope twice: in its jscpd scan step and again in the
"Explain failure" label. Widening a scope in one place and forgetting the other made the failure
message describe a scan that no longer ran. Each scope is now one job-env value, ``<NAME>_SCOPE_DIRS``,
read by both the scan and the explanation.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

WORKFLOW = Path(".github/workflows/duplication-guard.yml")

#: scope name -> the step id that scans it.
_SCOPE_STEPS = {
    "MAIN": "main_scope",
    "SLM": "slm_scope",
    "TOOLING": "tooling_scope",
    "CROSS_GUI": "cross_gui_scope",
    "CROSS_BACKEND": "cross_backend_scope",
}


def _job() -> dict:
    document = yaml.safe_load((repo_root() / WORKFLOW).read_text(encoding="utf-8"))
    return document["jobs"]["duplication-guard"]


def _step(job: dict, step_id: str) -> dict:
    return next(step for step in job["steps"] if step.get("id") == step_id)


def _trees(job: dict, name: str) -> list[str]:
    return job["env"][f"{name}_SCOPE_DIRS"].split()


def _tree_literals(text: str, trees: list[str]) -> list[str]:
    """The scope's trees that appear as a whole word in *text*."""
    return [t for t in trees if re.search(rf"(?<![\w/-]){re.escape(t)}(?![\w/-])", text)]


@pytest.mark.parametrize("name", sorted(_SCOPE_STEPS))
def test_each_scan_reads_its_scope_from_the_env(name: str) -> None:
    job = _job()
    run = _step(job, _SCOPE_STEPS[name])["run"]
    assert f'<<< "${{{name}_SCOPE_DIRS}}"' in run, f"{name}: the scan must read {name}_SCOPE_DIRS"
    assert "${scope[@]}" in run, f"{name}: the scan must pass the env-read trees to jscpd"
    assert _trees(job, name), f"{name}_SCOPE_DIRS is empty"


@pytest.mark.parametrize("name", sorted(_SCOPE_STEPS))
def test_no_scan_restates_its_trees(name: str) -> None:
    """The trees are written in the env value only; the scan step holds no literal copy."""
    job = _job()
    run = _step(job, _SCOPE_STEPS[name])["run"]
    scan_lines = [line for line in run.splitlines() if not line.lstrip().startswith(("-i ", "-i\t"))]
    found = _tree_literals("\n".join(scan_lines), _trees(job, name))
    assert not found, f"{name}: the scan step restates {found}; read {name}_SCOPE_DIRS instead"


def test_the_explanation_reads_every_scope_from_the_env() -> None:
    """The "Explain failure" step labels each scope from the same env value the scan used, never from a copy."""
    job = _job()
    explain = next(step for step in job["steps"] if step.get("name") == "Explain failure")["run"]
    for name in _SCOPE_STEPS:
        assert f"${{{name}_SCOPE_DIRS// / + }}" in explain, f"{name}: the failure label must derive from the env"
    all_trees = {t for name in _SCOPE_STEPS for t in _trees(job, name)}
    assert not _tree_literals(explain, sorted(all_trees)), "Explain failure restates a scope's trees"


def test_the_tooling_scope_still_covers_the_tooling_trees() -> None:
    """The tooling trees stay scanned (#18461), now as their own scope."""
    assert {"scripts", "tools", "pipeline-scripts"} <= set(_trees(_job(), "TOOLING"))
