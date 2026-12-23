# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stack run that selected tests is judged over what it collected, not the whole record (#23588, #23551).

Without the selection the aggregate failed every recorded file the run never collected and the floor of the
whole record; with it the required files and the floor are the selected scope, the full run is unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import suite_evidence

_RECORDED = {
    "repo_tests/a_test.py::t1": 1.0,
    "repo_tests/a_test.py::t2": 1.0,
    "scripts/selected_test.py::t1": 1.0,
    "scripts/selected_test.py::t2": 1.0,
    "scripts/other_test.py::t1": 1.0,
    ".claude/skills/claims-audit/test_verifiers.py::t1": 1.0,
    "autobot-backend/not_a_guard_root_test.py::t1": 1.0,
}


def _tree(tmp_path: Path) -> Path:
    (tmp_path / ".test_durations").write_text(json.dumps(_RECORDED), encoding="utf-8")
    for node in _RECORDED:
        target = tmp_path / node.split("::", 1)[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    return tmp_path


def test_full_run_requires_every_recorded_guard_file(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert suite_evidence.required_files(root) == [
        ".claude/skills/claims-audit/test_verifiers.py",
        "repo_tests/a_test.py",
        "scripts/other_test.py",
        "scripts/selected_test.py",
    ]
    assert suite_evidence.floor_for(root) == 5  # floor(6 * 0.9)


def test_selection_run_requires_only_repo_tests_and_the_selected_files(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    selection = frozenset({"scripts/selected_test.py"})
    assert suite_evidence.required_files(root, selection) == ["repo_tests/a_test.py", "scripts/selected_test.py"]
    assert suite_evidence.floor_for(root, selection=selection) == 3  # floor(4 * 0.9)


def test_selected_directory_covers_the_files_under_it(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    selection = frozenset({".claude/skills/claims-audit"})
    assert ".claude/skills/claims-audit/test_verifiers.py" in suite_evidence.required_files(root, selection)
    assert "scripts/other_test.py" not in suite_evidence.required_files(root, selection)


def test_meta_cli_reads_the_selection_file(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    selection_file = tmp_path / "stack-selection.txt"
    selection_file.write_text("scripts/selected_test.py\n", encoding="utf-8")
    meta = suite_evidence.build_meta(root, 1, 8, suite_evidence.read_selection(str(selection_file)))
    assert meta["required_files"] == ["repo_tests/a_test.py", "scripts/selected_test.py"]
    assert suite_evidence.read_selection("") is None
