# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A restated literal has one home (M4 class 1: #22577, #18056, #16121).

One value spelled in several places drifts: a message that equals a constant in one producer and a retyped
string in another cannot be compared by equality, and a duration or an extension list restated beside the code
that enforces it goes stale silently. Each row below names a literal, the one module that owns it, and the
population that must not retype it. Later literals of the class add a row; nothing here is an exemption list.

**What this detects:** a non-docstring string literal matching the row's pattern in a tracked, non-test Python
file under the row's scope, other than the home file itself. An f-string part counts.

**What it does not detect:** the same value spelled in words, built by concatenation across literals, or held
in a non-Python file. Those are out of reach of a syntactic check, and nothing here claims them.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared", "autobot-infrastructure")
#: Pytest test trees and modules stay out (their literals are fixtures); `test_*.py` scripts are scanned.
_TEST_FILE = re.compile(r"(^|/)(tests?/|[^/]*_test\.py$|conftest\.py$)")
#: A `test_*.py` that imports pytest is a test module (its literals are fixtures); one that does not is a script.
_PYTEST_IMPORT = re.compile(r"(?m)^\s*(import pytest\b|from pytest\b)")


def _is_pytest_module(root: Path, rel: str) -> bool:
    if not re.search(r"(^|/)test_[^/]*\.py$", rel):
        return False
    return bool(_PYTEST_IMPORT.search((root / rel).read_text(encoding="utf-8", errors="replace")))


def _source_files(root: Path) -> list[str]:
    try:
        paths = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [p for p in paths if p.endswith(".py") and not _TEST_FILE.search(p) and not _is_pytest_module(root, p)]


def _all_python(root: Path) -> int:
    try:
        return sum(1 for p in tracked_paths(root, *_ROOTS) if p.endswith(".py"))
    except EmptyEnumeration:
        return 0


#: Measured 2026-11-03: non-test source is about 54% of tracked .py under these roots.
REACH = declare(
    "restated-literal-one-home",
    discover=_source_files,
    reference=_all_python,
    min_fraction=0.4,
    what="non-test python source",
    roots=_ROOTS,
)


@dataclass(frozen=True)
class Row:
    """One literal: who owns it, which files must not retype it, and what a retyping looks like."""

    name: str
    issue: int
    pattern: re.Pattern
    home: str
    scope: tuple[str, ...]


ROWS = (
    Row(
        name="FACT_NOT_FOUND",
        issue=22577,
        pattern=re.compile(r"\bFact not found\b"),
        home="autobot-backend/knowledge/fact_delete.py",
        scope=("autobot-backend/",),
    ),
)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def string_literals(source: str) -> list[str]:
    """Every non-docstring string literal (f-string parts included) in *source*."""
    try:
        tree = parse_cache.parse(source)
    except SyntaxError:
        return []
    skip = _docstring_nodes(tree)
    nodes = (n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    return [n.value for n in nodes if id(n) not in skip]


def restaters(row: Row, root: Path, rels) -> list[str]:
    """Files under the row's scope, other than its home, that spell the literal."""
    found = []
    for rel in rels:
        if rel == row.home or not rel.startswith(row.scope):
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if row.pattern.search(text) and any(row.pattern.search(s) for s in string_literals(text)):
            found.append(rel)
    return found


def _examined() -> list[str]:
    examined = REACH.examined(_ROOT)
    REACH.completed(len(examined), _ROOT)
    return examined


@pytest.mark.parametrize("row", ROWS, ids=lambda r: f"{r.name}-{r.issue}")
def test_the_literal_has_one_home(row):
    rels = _examined()
    assert row.home in rels, f"{row.name}: home {row.home} is not in the scanned population; the row is blind"
    spelled = restaters(row, _ROOT, rels)
    assert (
        not spelled
    ), f"{row.name} (#{row.issue}) is retyped in {spelled}. Import it from {row.home} and compare by equality."


@pytest.mark.parametrize("row", ROWS, ids=lambda r: f"{r.name}-{r.issue}")
def test_the_home_still_spells_the_literal(row):
    """Control: the home holds the literal, so a clean sweep above is not an empty pattern."""
    text = (_ROOT / row.home).read_text(encoding="utf-8")
    assert any(row.pattern.search(s) for s in string_literals(text)), f"{row.home} no longer spells {row.name}"


def test_the_detector_reads_literals_not_prose(tmp_path):
    row = ROWS[0]
    (tmp_path / "autobot-backend").mkdir()
    (tmp_path / "autobot-backend/a.py").write_text('x = {"message": "Fact not found"}\n', encoding="utf-8")
    (tmp_path / "autobot-backend/b.py").write_text('y = f"Fact not found: {i}"\n', encoding="utf-8")
    (tmp_path / "autobot-backend/c.py").write_text('"""Says Fact not found."""\nz = FACT_NOT_FOUND\n', encoding="utf-8")
    rels = ["autobot-backend/a.py", "autobot-backend/b.py", "autobot-backend/c.py"]
    assert restaters(row, tmp_path, rels) == ["autobot-backend/a.py", "autobot-backend/b.py"]
