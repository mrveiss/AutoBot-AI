# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No code-intelligence module re-opens a discovered path by name (#21289).

``discover_files`` walks by directory descriptor, but a detector that then calls ``open(path)`` /
``Path.read_text()`` on the discovered path re-resolves every component by name, so a directory swapped
for an out-of-root symlink between discovery and read is followed (TOCTOU, THREAT_MODEL.md section 1).
Every source read goes through ``code_intelligence.python_files.read_source_text``.

A read-mode ``open()``, ``.open()``, ``.read_text()`` or ``.read_bytes()`` call in a non-test module of
``autobot-backend/code_intelligence`` fails unless its enclosing function (qualified name) is in
``_NOT_DISCOVERED_READS`` for that module, with the reason its path is never a discovered one: a NEW
by-name read in an allowlisted module fails too. A stale allowlist entry fails as well.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache

_PKG = repo_root() / "autobot-backend" / "code_intelligence"
_HELPER = "read_source_text"
_READ_ATTRS = {"read_text", "read_bytes", "open"}

# (module, qualified function) allowed a by-name read, each with why the path is not one ``discover_files`` produced.
_NOT_DISCOVERED_READS: Dict[Tuple[str, str], str] = {
    ("python_files.py", "read_source_text"): "the helper's own fallback for a path no discovery covered",
    ("log_pattern_miner.py", "LogPatternMiner.parse_file"): (
        "reads log files named by the caller, not discovered source"
    ),
}

# Reach floor: non-test modules parsed (the glob must find the tree). Lower only when the tree holds fewer.
_MODULE_FLOOR = 97


def _modules() -> List[Path]:
    return [p for p in sorted(_PKG.rglob("*.py")) if "test" not in p.parts and not is_test_filename(p.name)]


def _mode_arg(call: ast.Call, position: int) -> str | None:
    """The literal ``mode`` of an ``open`` call: positional *position* or the ``mode=`` keyword."""
    candidates = [*call.args[position : position + 1], *(k.value for k in call.keywords if k.arg == "mode")]
    for arg in candidates:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return None


def _is_write_only(mode: str | None) -> bool:
    """A mode that cannot read: ``w``/``a``/``x`` without ``+``. ``r+``/``rb+``/``w+`` can read."""
    return mode is not None and any(m in mode for m in "wax") and "+" not in mode


def _is_read_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "open" and not _is_write_only(_mode_arg(node, 1))
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr == "open":  # ``Path.open(mode)``: the mode is positional 0
        return not _is_write_only(_mode_arg(node, 0))
    return func.attr in _READ_ATTRS  # read_text/read_bytes: positional args are encoding/errors, never a mode


def _walk(node: ast.AST, scope: Tuple[str, ...]):
    """Yield ``(node, qualified enclosing function/class name)`` for every node below *node*."""
    for child in ast.iter_child_nodes(node):
        named = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        inner = scope + (child.name,) if named else scope
        yield child, ".".join(inner)
        yield from _walk(child, inner)


def _scan() -> tuple[Dict[Tuple[str, str], List[int]], int, int]:
    """``(reads by (module, function), modules parsed, nodes visited)``: the last two measure reach."""
    reads: Dict[Tuple[str, str], List[int]] = {}
    parsed = visited = 0
    for path in _modules():
        tree = parse_cache.parse(path.read_text(encoding="utf-8"))
        parsed += 1
        rel = path.relative_to(_PKG).as_posix()
        for node, qualname in _walk(tree, ()):
            visited += 1
            if _is_read_call(node):
                reads.setdefault((rel, qualname), []).append(node.lineno)
    return reads, parsed, visited


def test_sweep_sees_the_tree():
    reads, parsed, visited = _scan()
    assert parsed == len(_modules()) >= _MODULE_FLOOR, f"FIX THE SWEEP: parsed {parsed}, floor {_MODULE_FLOOR}"
    assert visited > parsed, "FIX THE SWEEP: the walk visited no nodes below the module bodies"
    assert reads, "FIX THE SWEEP: no read call matched anywhere; the allowlisted modules alone must match"


def test_no_module_reopens_a_path_by_name():
    reads, _, _ = _scan()
    offenders = {key: lines for key, lines in reads.items() if key not in _NOT_DISCOVERED_READS}
    assert not offenders, f"read through python_files.{_HELPER}, not by name: {offenders}"


def test_allowlist_has_no_stale_entries():
    reads, _, _ = _scan()
    stale = sorted(key for key in _NOT_DISCOVERED_READS if key not in reads)
    assert not stale, f"allowlisted functions with no by-name read left: {stale}"


def _call(source: str) -> ast.Call:
    return ast.parse(source).body[0].value  # type: ignore[attr-defined]


_SHOULD_TRIP = [
    "open(path)",
    "open(path, 'r')",
    "open(path, 'r+')",
    "open(path, 'rb+')",
    "open(path, mode='r+')",
    "Path(path).open()",
    "Path(path).open('rb')",
    "Path(path).read_text()",
    "Path(path).read_text('utf-8', 'replace')",
    "Path(path).read_bytes()",
]
_SHOULD_NOT_TRIP = [
    "open(path, 'w')",
    "open(path, 'wb')",
    "open(path, 'a')",
    "open(path, mode='x')",
    "Path(path).open('w')",
    "Path(path).open(mode='a')",
    "print(path)",
    "helper(path, 'w')",
]


@pytest.mark.parametrize("source", _SHOULD_TRIP)
def test_detector_trips_on_a_read(source):
    assert _is_read_call(_call(source)), source


@pytest.mark.parametrize("source", _SHOULD_NOT_TRIP)
def test_detector_ignores_a_write_or_unrelated_call(source):
    assert not _is_read_call(_call(source)), source
