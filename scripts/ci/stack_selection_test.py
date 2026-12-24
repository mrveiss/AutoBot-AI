# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``stack_selection.sh`` and ``stack_selection_targets.sh`` (#23551): every ambiguity is a full run, never fewer tests.

The selector is replaced by a stub on PATH-relative ``pipeline-scripts/targeted_tests.py`` so each fail-closed branch
of the shell wrapper is reached on its own.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
SELECTION = SCRIPTS / "stack_selection.sh"
TARGETS = SCRIPTS / "stack_selection_targets.sh"
SHA = "a" * 40  # any non-zero commit id


def _run_wrapper(tmp_path: Path, stub_body: str, base: str = SHA, ordinal: str = "3") -> tuple[str, str, str]:
    """``(selection file text, GITHUB_ENV text, stdout)`` of the wrapper run against a stub selector."""
    (tmp_path / "pipeline-scripts").mkdir()
    (tmp_path / "pipeline-scripts" / "targeted_tests.py").write_text(stub_body, encoding="utf-8")
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "python").symlink_to(sys.executable)
    github_env, out = tmp_path / "github_env", tmp_path / "selection.txt"
    env = {**os.environ, "PATH": f"{shim}:{os.environ['PATH']}", "GITHUB_ENV": str(github_env)}
    env["GITHUB_STEP_SUMMARY"] = str(tmp_path / "summary")  # never the real run's summary (#23643)
    run = subprocess.run(
        ["bash", str(SELECTION), base, ordinal, str(out)], cwd=tmp_path, env=env, capture_output=True, check=True
    )
    return (
        out.read_text(encoding="utf-8") if out.exists() else "",
        github_env.read_text(encoding="utf-8"),
        run.stdout.decode(),
    )


def test_a_selection_is_recorded_as_active(tmp_path: Path) -> None:
    _, env_text, stdout = _run_wrapper(tmp_path, "print('a/test_one.py')\nprint('a/test_two.py')\n")
    assert env_text == "STACK_SELECTION=true\n"
    assert "2 test file(s)" in stdout


def test_an_empty_selector_output_is_an_active_empty_selection(tmp_path: Path) -> None:
    _, env_text, stdout = _run_wrapper(tmp_path, "")
    assert env_text == "STACK_SELECTION=true\n"
    assert "0 test file(s)" in stdout


def test_a_selector_that_prints_full_runs_the_whole_suite(tmp_path: Path) -> None:
    _, env_text, stdout = _run_wrapper(tmp_path, "print('FULL')\n")
    assert env_text == "STACK_SELECTION=false\n"
    assert "whole suite" in stdout


def test_a_selector_exiting_non_zero_runs_the_whole_suite(tmp_path: Path) -> None:
    _, env_text, _ = _run_wrapper(tmp_path, "import sys\nprint('a/test_one.py')\nsys.exit(2)\n")
    assert env_text == "STACK_SELECTION=false\n"


@pytest.mark.parametrize("base", ["", "0000000000000000000000000000000000000000", "0"])
def test_a_missing_or_zero_base_runs_the_whole_suite_without_asking_the_selector(tmp_path: Path, base: str) -> None:
    _, env_text, _ = _run_wrapper(tmp_path, "raise SystemExit('the selector must not be called')\n", base=base)
    assert env_text == "STACK_SELECTION=false\n"


def _targets(tmp_path: Path, selected: str, *dirs: str) -> list[str]:
    listing = tmp_path / "sel.txt"
    listing.write_text(selected, encoding="utf-8")
    run = subprocess.run(["bash", str(TARGETS), str(listing), *dirs], capture_output=True, check=True)
    return run.stdout.decode().splitlines()


def test_targets_keep_only_paths_under_the_given_directories(tmp_path: Path) -> None:
    selected = "autobot-backend/t/test_a.py\nautobot-slm-backend/t/test_b.py\nelsewhere/test_c.py\n"
    assert _targets(tmp_path, selected, "autobot-backend") == ["autobot-backend/t/test_a.py"]
    assert _targets(tmp_path, selected, "autobot-slm-backend/") == ["autobot-slm-backend/t/test_b.py"]
    assert _targets(tmp_path, selected, "libs") == []


def test_a_directory_name_is_not_a_prefix_match(tmp_path: Path) -> None:
    assert _targets(tmp_path, "autobot-backend-extra/test_a.py\n", "autobot-backend") == []


@pytest.mark.parametrize(
    "stub, expected",
    [
        ("print('a/test_one.py')\n", "scoped 1 test file(s) plus repo_tests/"),
        (
            "import sys\nsys.stderr.write('FULL: fallback path: pytest.ini\\n')\nprint('FULL')\n",
            "fallback path: pytest.ini",
        ),
    ],
)
def test_the_step_summary_states_the_mode(tmp_path: Path, monkeypatch, stub: str, expected: str) -> None:
    real = tmp_path / "real-run-summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(real))
    _run_wrapper(tmp_path, stub)
    assert expected in (tmp_path / "summary").read_text(encoding="utf-8")
    assert not real.exists()
