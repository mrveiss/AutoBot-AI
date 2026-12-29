# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No public name of ``media/document`` lives on its tests alone (#15374).

The page lookups had tests, no caller, and so looked finished for months. A caller inside the package counts only
when something calls that one in turn: ``pages_for_span`` had a caller that nobody called.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from pathlib import Path

from autobot_shared.testfile_names import is_test_filename

_PACKAGE = Path(__file__).resolve().parent
_BACKEND = _PACKAGE.parent.parent
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_IMPORTS_THE_PACKAGE = re.compile(r"\bmedia\.document\b|\bfrom media import\b")
#: Offered on purpose without a caller, each with its reason.
_NO_CALLER_YET = {
    "require_ocr": "for a caller that wants a failure instead of a document without its scanned pages (#13896)",
    "OcrUnavailableError": "what require_ocr raises",
}


def _names(node: ast.AST) -> set[str]:
    found: set[str] = set()
    for part in ast.walk(node):
        if isinstance(part, ast.Name):
            found.add(part.id)
        elif isinstance(part, ast.Attribute):
            found.add(part.attr)
        elif isinstance(part, ast.ImportFrom):
            found |= {alias.name for alias in part.names}
    return found


def _without_a_caller(package: Iterable[str], others: Iterable[str]) -> set[str]:
    """The definitions in the sources *package* that no source in *others* reaches, directly or through another one."""
    uses: dict[str, set[str]] = {}
    reached: set[str] = set()
    for source in package:
        for node in ast.parse(source).body:
            if isinstance(node, _DEFINITIONS):
                uses.setdefault(node.name, set()).update(_names(node) - {node.name})
            elif not isinstance(node, (ast.Import, ast.ImportFrom)):
                reached |= _names(node)
    for source in others:
        reached |= _names(ast.parse(source))
    waiting, called = [name for name in uses if name in reached], set()
    while waiting:
        name = waiting.pop()
        if name not in called:
            called.add(name)
            waiting += [used for used in uses[name] if used in uses]
    return set(uses) - called


def _is_test(path: Path) -> bool:
    return is_test_filename(path.name) or bool({"tests", "testkit"} & set(path.relative_to(_BACKEND).parts))


def _sources() -> tuple[list[str], list[str]]:
    package = [path.read_text(encoding="utf-8") for path in _PACKAGE.rglob("*.py") if not _is_test(path)]
    others = []
    for path in _BACKEND.rglob("*.py"):
        if _PACKAGE not in path.parents and not _is_test(path):
            source = path.read_text(encoding="utf-8", errors="replace")
            if _IMPORTS_THE_PACKAGE.search(source):
                others.append(source)
    return package, others


def test_every_public_name_is_reached_from_outside_the_tests() -> None:
    package, others = _sources()
    assert len(package) >= 8 and len(others) >= 6, "the package or its callers were not found"
    unreached = {name for name in _without_a_caller(package, others) if not name.startswith("_")}
    assert unreached == set(_NO_CALLER_YET), "wire the name in, or retire it with proof that its work is done elsewhere"


def test_a_name_whose_only_caller_has_none_is_found() -> None:
    chain = "def lookup(): ...\n\ndef mapper():\n    return lookup()\n\n"
    package = [chain, "def render():\n    return _join()\n\ndef _join(): ..."]
    assert _without_a_caller(package, ["from media.document.x import render"]) == {"lookup", "mapper"}
    assert _without_a_caller(package, ["from media.document import x\nx.mapper()"]) == {"render", "_join"}
