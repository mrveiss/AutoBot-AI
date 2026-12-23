#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The importers rule of ``targeted_tests.py`` (#23083): which test files import a changed source module.

Split out of ``targeted_tests.py`` so neither file passes the size ceiling. Stdlib only, besides the two shared
helpers every selection file uses.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autobot_shared.testfile_names import is_test_filename  # noqa: E402  # the one test-file rule (#21078)
from tools.lint._comment_syntax import strip_trailing_comment  # noqa: E402  # the one comment stripper (#17941)

#: The SLM backend collides on package names with autobot-backend, so it runs in its own pytest session (#13084).
SLM_BACKEND_DIR = "autobot-slm-backend"
_IMPORT_FROM = re.compile(r"^\s*from\s+(\.*[A-Za-z_][\w.]*|\.+)\s+import\s+(.*)$")
_IMPORT_PLAIN = re.compile(r"^\s*import\s+([A-Za-z_][\w.\s,]*)")


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return is_test_filename(name, include_js=False, include_conftest=False)


def pythonpath_roots(ini_text: str) -> List[str]:
    """The ``pythonpath`` entries of a pytest.ini (what makes a module importable as a dotted name)."""
    match = re.search(r"^pythonpath\s*=\s*(.*)$", ini_text, re.MULTILINE)
    return match.group(1).split() if match else ["."]


def module_names(path: str, roots: Sequence[str]) -> List[str]:
    """Dotted import names of a source file, one per pythonpath root that contains it."""
    out: List[str] = []
    for root in roots:
        rel = path if root == "." else path[len(root) + 1 :] if path.startswith(root + "/") else ""
        parts = rel[:-3].split("/") if rel.endswith(".py") else []
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(part.isidentifier() for part in parts):
            out.append(".".join(parts))
    return out


def _dotted(head: str, tail: str) -> str:
    return f"{head}.{tail}" if head and tail else head or tail


def absolute_modules(module: str, packages: Sequence[str]) -> List[str]:
    """``module`` as written -> absolute dotted names.

    A leading-dot module (``.admission``, ``..x``, ``.``) is resolved against each candidate package of the importing
    file (one per pythonpath root that contains it); one that climbs above the top package resolves to nothing.
    """
    if not module.startswith("."):
        return [module]
    rest = module.lstrip(".")
    up = len(module) - len(rest) - 1
    out: List[str] = []
    for package in packages:
        parts = package.split(".") if package else []
        if up <= len(parts):
            name = _dotted(".".join(parts[: len(parts) - up]), rest)
            out += [name] if name else []
    return out


def _joined(text: str) -> str:
    """Join a parenthesised ``from x import (\\n a,\\n b)`` block and backslash continuations onto one line."""
    text = text.replace("\\\n", " ")

    def one(match: "re.Match[str]") -> str:
        body = " ".join(strip_trailing_comment(line, ("#",)) for line in match.group(2).split("\n"))
        return match.group(1) + body + ")"

    return re.sub(r"(^[ \t]*from\s+[\w.]+\s+import\s*\()([^)]*)\)", one, text, flags=re.MULTILINE)


def _from_names(rest: str) -> List[str]:
    """Names of a ``from m import <rest>``: the token before any ``as``, so ``d as e`` yields ``d`` only."""
    parts = re.split(r"[,()]", strip_trailing_comment(rest, ("#",)))
    return [t[0] for t in (part.split() for part in parts) if t and t[0].isidentifier()]


def imported_names(text: str, packages: Sequence[str] = ()) -> Set[str]:
    """Every module a file imports, plus ``<pkg>.<name>`` for each name of a ``from <pkg> import <name>``.

    ``packages`` are the importing file's own dotted packages: they resolve its relative imports (``from .x import y``).
    """
    out: Set[str] = set()
    for line in _joined(text).splitlines():
        found = _IMPORT_FROM.match(line)
        if found:
            module, rest = found.groups()
            for absolute in absolute_modules(module, packages):
                out.add(absolute)
                out.update(_dotted(absolute, n) for n in _from_names(rest))
            continue
        plain = _IMPORT_PLAIN.match(line)
        if plain:
            out.update(part.split()[0] for part in plain.group(1).split(",") if part.split())
    return out


def _scope(path: str) -> str:
    """Which import namespace a path lives in: the two backends collide on ``api``/``services`` (#13084)."""
    if path.startswith(SLM_BACKEND_DIR + "/"):
        return "slm"
    return "backend" if path.startswith("autobot-backend/") else "shared"


def wanted_names(changed: Iterable[str], roots: Sequence[str]) -> Dict[str, Tuple[Set[str], Set[str]]]:
    """``{"slm"|"backend": (exact names, package names)}`` the changed source files make importable.

    A changed package initialiser runs whenever any module below it is imported, so its name also matches
    ``<name>.<child>`` imports (the package set); an ordinary module matches its exact name only.
    """
    exact: Dict[str, Set[str]] = {"slm": set(), "backend": set(), "shared": set()}
    package: Dict[str, Set[str]] = {"slm": set(), "backend": set(), "shared": set()}
    for path in (p for p in changed if p.endswith(".py") and not is_test_file(p)):
        names = module_names(path, roots)
        exact[_scope(path)].update(names)
        if path.rsplit("/", 1)[-1] == "__init__.py":
            package[_scope(path)].update(names)
    return {k: (exact[k] | exact["shared"], package[k] | package["shared"]) for k in ("slm", "backend")}


def _test_packages(path: str, roots: Sequence[str]) -> List[str]:
    """The dotted package of a test file under each pythonpath root: where its relative imports start."""
    return [name.rpartition(".")[0] for name in module_names(path, roots)]


_Index = Dict[str, List[str]]


def _importer_index(sources: Mapping[str, str], roots: Sequence[str]) -> Tuple[_Index, _Index]:
    """``(by name, by package)``: source paths keyed by each name they import / each dotted prefix of one."""
    exact: Dict[str, List[str]] = {}
    prefix: Dict[str, List[str]] = {}
    for path, text in sources.items():
        for name in imported_names(text, _test_packages(path, roots)):
            exact.setdefault(name, []).append(path)
            parts = name.split(".")
            for end in range(1, len(parts)):
                prefix.setdefault(".".join(parts[:end]), []).append(path)
    return exact, prefix


def _may_import(importer: str, imported: str) -> bool:
    """The namespace rule of ``importer_tests``: SLM files see SLM and shared names, all others backend and shared."""
    return (_scope(importer) == "slm") == (_scope(imported) == "slm") or _scope(imported) == "shared"


def reached_sources(changed: Iterable[str], sources: Mapping[str, str], roots: Sequence[str]) -> Set[str]:
    """Source files that import a changed module, directly or through other source files (transitive closure).

    A test importing none of the changed modules still breaks with them when a module it imports does. Follows the
    namespace rule of ``importer_tests`` and, like it, treats a package initialiser as imported by any child import.
    """
    exact, prefix = _importer_index(sources, roots)
    seen: Set[str] = set()
    queue = [p for p in dict.fromkeys(changed) if p.endswith(".py") and not is_test_file(p)]
    while queue:
        path = queue.pop()
        is_package = path.rsplit("/", 1)[-1] == "__init__.py"
        for name in module_names(path, roots):
            found = exact.get(name, []) + (prefix.get(name, []) if is_package else [])
            fresh = [f for f in found if f not in seen and _may_import(f, path)]
            seen.update(fresh)
            queue += fresh
    return seen


def importer_tests(
    changed: Iterable[str],
    tests: Mapping[str, str],
    roots: Sequence[str],
    sources: Optional[Mapping[str, str]] = None,
) -> List[str]:
    """Test files importing a changed source module; sorted, never truncated.

    SLM tests match only SLM and shared module names, every other test only backend and shared ones, so a changed
    ``autobot-backend/services/x.py`` never selects an SLM test importing its own ``services.x`` (nor the reverse).
    Relative imports are resolved from the test's own package. ``roots`` should include the SLM root (pytest.ini's
    ``pythonpath`` omits it). ``sources`` (every non-test ``.py`` and its text) turns the rule transitive: a source
    that imports a changed module counts as changed, to a fixpoint.
    """
    changed_set = set(changed)
    wanted = wanted_names(changed_set | reached_sources(changed_set, sources or {}, roots), roots)
    out = []
    for path, text in tests.items():
        exact, packages = wanted["slm" if _scope(path) == "slm" else "backend"]
        names = imported_names(text, _test_packages(path, roots))
        if path not in changed_set and (exact & names or any(n.startswith(p + ".") for n in names for p in packages)):
            out.append(path)
    return sorted(out)
