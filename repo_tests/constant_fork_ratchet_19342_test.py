# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""One constant name, one value: a shrinking baseline of the names that still have several (#19342).

The detector is the symbol-fork sweep (``autobot_shared.symbol_forks``, #17312), which states the
boundary. The baseline holds names judged different concepts under #19342 and the rows still open
there. A new constant takes its own name, or imports the value from its one home.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.symbol_forks import FORK_ROOTS, ForkScan, fork_find_clusters, scan_symbol_forks
from tools.lint.check_symbol_forks import MIN_FILES_PARSED

_BASELINE = repo_root() / "repo_tests" / "constant_fork_baseline.json"


def _baseline() -> list[str]:
    return json.loads(_BASELINE.read_text(encoding="utf-8"))["constants"]


@functools.lru_cache(maxsize=1)
def _tree_scan() -> ForkScan:
    return scan_symbol_forks(repo_root())


def _planted(tmp_path: Path, files: dict[str, str]) -> dict[str, dict[str, str]]:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return fork_find_clusters([Path(rel) for rel in files], tmp_path).constants


def test_no_new_constant_name_with_two_values() -> None:
    scan = _tree_scan()
    assert scan.parsed >= MIN_FILES_PARSED, f"the sweep read {scan.parsed} files, so it has no verdict"
    new = sorted(set(scan.constants) - set(_baseline()))
    assert not new, "give the new constant its own name, or import the one value:\n" + "\n".join(
        f"{name}: {scan.constants[name]}" for name in new
    )


def test_the_baseline_only_shrinks() -> None:
    stale = sorted(set(_baseline()) - set(_tree_scan().constants))
    assert not stale, f"delete from {_BASELINE.name}, these names have one value now: {stale}"


def test_the_baseline_is_sorted_and_names_its_roots() -> None:
    assert _baseline() == sorted(set(_baseline()))
    boundary = json.loads(_BASELINE.read_text(encoding="utf-8"))["_boundary"]
    assert all(root in boundary for root in FORK_ROOTS)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("LIMIT_SECONDS = 300\n", "LIMIT_SECONDS = 60\n"),
        ("LIMIT_SECONDS: int = 300\n", "LIMIT_SECONDS: int = 60\n"),
        ("SKIPPED = ('a', 'b')\n", "SKIPPED = frozenset({'a'})\n"),
        ("BOT = 'one'\n", "BOT = 'two'\n"),
    ],
)
def test_a_second_value_under_one_name_is_found(tmp_path, first: str, second: str) -> None:
    assert len(_planted(tmp_path, {"a.py": first, "b.py": second})) == 1


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("LIMIT_SECONDS = 300\n", "LIMIT_SECONDS = 300.0\n"),
        ("SKIPPED = {'a', 'b'}\n", "SKIPPED = frozenset(['b', 'a'])\n"),
        ("_LIMIT = 1\n", "_LIMIT = 2\n"),
        ("LIMIT = int('1')\n", "LIMIT = 2\n"),
        ("limit = 1\n", "limit = 2\n"),
    ],
)
def test_what_is_not_a_second_value(tmp_path, first: str, second: str) -> None:
    assert _planted(tmp_path, {"a.py": first, "b.py": second}) == {}


def test_a_test_file_is_outside_the_population(tmp_path) -> None:
    assert _planted(tmp_path, {"a.py": "LIMIT = 1\n", "a_test.py": "LIMIT = 2\n"}) == {}
