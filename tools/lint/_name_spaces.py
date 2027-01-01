# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Three more name spaces of the symbol-fork ratchet (#23421).

``check_symbol_forks`` counts module-level class/def names. The same defect, one name for two
things, also lives in top-level package names, constants and frontend file names. These are the
pure collectors; ``repo_tests/symbol_fork_name_spaces_23421_test.py`` enforces them against the
sections of ``repo_tests/symbol_fork_baseline.json``. Boundaries: ``NAME_SPACE_BOUNDARY``.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

from autobot_shared.symbol_forks import fork_in_population, fork_is_test_file
from autobot_shared.testfile_names import is_test_filename

#: Directories that are put on the import path; ``""`` is the repository root.
IMPORT_TREES = (
    "autobot-backend",
    "autobot-slm-backend",
    "autobot-npu-worker",
    "autobot-tts-worker",
    "autobot-browser-worker",
    "",
)
#: Entry points, listed by name: each tree is meant to have its own.
PYTHON_ENTRY_POINTS = frozenset({"__init__", "__main__", "conftest", "main", "setup"})
PACKAGE_SKIPPED_DIRS = frozenset({"__pycache__", "node_modules", "venv", ".venv"})

CONSTANT_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
#: Calls whose result must be named after the variable, so the repeat is not a second concept.
TYPE_PARAMETER_CALLS = frozenset({"TypeVar", "ParamSpec", "NewType"})

BASENAME_ROOTS = ("autobot-frontend", "autobot-slm-frontend", "libs/autobot-ui", "autobot-plugins")
FRONTEND_ENTRY_POINTS = frozenset({"App.vue", "index.ts", "index.js"})
FRONTEND_SKIPPED_DIRS = frozenset(
    {"node_modules", "dist", "tests", "__tests__", "__mocks__", "e2e", "generated", "_generated"}
)
FRONTEND_SKIPPED_FILE = re.compile(r"(\.test\.|\.spec\.|\.stories\.|\.d\.ts$)")
_HOOK_STEM = re.compile(r"^use[A-Z]")

NAME_SPACE_BOUNDARY = (
    " NAME SPACES (#23421, tools/lint/_name_spaces.py). 'packages': a top-level package or module name "
    f"importable from >=2 of {[t or '<repository root>' for t in IMPORT_TREES]}, not counting test files, "
    f"{sorted(PACKAGE_SKIPPED_DIRS | {'tests'})} dirs, names that are not identifiers, and the entry points "
    f"{sorted(PYTHON_ENTRY_POINTS)}. 'constants': an UPPER_CASE name assigned at module level in >=2 files "
    "of the same population as 'clusters' (equal values count too), not counting a rebinding of the same "
    f"name (X = module.X) or {sorted(TYPE_PARAMETER_CALLS)} results. 'frontend_names': a basename found in "
    f">=2 files under {list(BASENAME_ROOTS)} among .vue files and .ts/.js composables and stores (in a "
    "composables/ or stores/ dir, or named useX), not counting tests, specs, stories, .d.ts, "
    f"{sorted(FRONTEND_SKIPPED_DIRS)} dirs, thin re-exports of the kit, and the entry points "
    f"{sorted(FRONTEND_ENTRY_POINTS)}."
)


def _collisions(found: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """``{name: sorted places}`` for the names seen in two or more places."""
    places: dict[str, set[str]] = defaultdict(set)
    for name, place in found:
        places[name].add(place)
    return {name: sorted(where) for name, where in places.items() if len(where) > 1}


def _top_level_name(rel: str, tree: str) -> str:
    """The name *rel* makes importable from *tree*, or ``""``."""
    if tree and not rel.startswith(f"{tree}/"):
        return ""
    head, _, rest = rel[len(tree) + 1 if tree else 0 :].partition("/")
    name = head if rest else head.removesuffix(".py")
    return name if name.isidentifier() and name not in PYTHON_ENTRY_POINTS else ""


def package_collisions(rels: Iterable[str]) -> dict[str, list[str]]:
    """Top-level names importable from two or more trees, among the tracked ``.py`` *rels*."""
    found = []
    for rel in rels:
        path = Path(rel)
        if not rel.endswith(".py") or PACKAGE_SKIPPED_DIRS & set(path.parts) or fork_is_test_file(path):
            continue
        found += [(name, tree or ".") for tree in IMPORT_TREES if (name := _top_level_name(rel, tree))]
    return _collisions(found)


def _is_binding(name: str, value: ast.expr) -> bool:
    """True when *value* only re-binds *name*, or is a type parameter named after it."""
    if isinstance(value, (ast.Name, ast.Attribute)):
        return (value.id if isinstance(value, ast.Name) else value.attr) == name
    func = getattr(value, "func", None)
    return (getattr(func, "id", None) or getattr(func, "attr", None)) in TYPE_PARAMETER_CALLS


def constant_names(tree: ast.Module) -> set[str]:
    """The constant names *tree* defines at module level."""
    names: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        targets = [e for t in targets for e in (t.elts if isinstance(t, ast.Tuple) else [t])]
        names.update(
            t.id
            for t in targets
            if isinstance(t, ast.Name) and CONSTANT_NAME.match(t.id) and not _is_binding(t.id, node.value)
        )
    return names


def constant_collisions(
    rels: Iterable[str], root: Path, parse: Callable[[str], ast.Module] = ast.parse
) -> tuple[dict[str, list[str]], int]:
    """``(collisions, files parsed)`` over the ``.py`` *rels* that are in the fork population.

    A file that does not parse raises: skipped, its constants would go uncounted without a word.
    """
    found, parsed = [], 0
    for rel in rels:
        if not rel.endswith(".py") or not fork_in_population(Path(rel)):
            continue
        try:
            tree = parse((root / rel).read_text(encoding="utf-8"))
        except (SyntaxError, ValueError) as error:
            raise ValueError(f"{rel} does not parse, so its constants cannot be counted: {error}") from error
        parsed += 1
        found += [(name, rel) for name in constant_names(tree)]
    return _collisions(found), parsed


def is_frontend_named_file(rel: str) -> bool:
    """True for a component, composable or store file that the basename rule counts."""
    path = PurePosixPath(rel)
    if not any(rel.startswith(f"{root}/") for root in BASENAME_ROOTS) or path.name in FRONTEND_ENTRY_POINTS:
        return False
    if FRONTEND_SKIPPED_DIRS & set(path.parts) or FRONTEND_SKIPPED_FILE.search(path.name):
        return False
    if path.suffix == ".vue":
        return True
    if path.suffix not in (".ts", ".js") or is_test_filename(path.name):
        return False
    return bool({"composables", "stores"} & set(path.parts[:-1]) or _HOOK_STEM.match(path.stem))


def basename_collisions(rels: Iterable[str], root: Path, is_reexport: Callable[[str], bool]) -> dict[str, list[str]]:
    """Frontend basenames carried by two or more files; a file *is_reexport* accepts is a binding."""
    found = []
    for rel in rels:
        if not is_frontend_named_file(rel):
            continue
        if not rel.endswith(".vue") and is_reexport((root / rel).read_text(encoding="utf-8")):
            continue
        found.append((PurePosixPath(rel).name, rel))
    return _collisions(found)
