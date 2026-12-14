# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No module-level constant is a root counted off its own file depth (#18101 AC2).

`root_resolver_single_source_18101_test` catches a FUNCTION that returns the climb. The same answer
re-derived as a module constant escaped it: `_CHECKOUT_PLUGINS = Path(__file__).resolve().parents[1] / ...`
named the install root on a host, where the plugins live one level lower, and every start logged a
phantom trusted root. `autobot_shared.paths.project_root()` owns the answer for both layouts.

FLAGGED, both spellings of "derives a repo-root location from file depth":
- a bare climb: `Path(__file__)[.resolve()].parents[N>=1]`, two or more `.parent` hops, or nested
  `os.path.dirname`. A name bound earlier from `__file__` (`_HERE = Path(__file__).resolve()`) counts as `__file__`.
- a climb of two or more hops that LANDS ON THE REPOSITORY ROOT (the file sits N-1 directories deep) and is
  joined to a top-level entry of the tree: `parents[1] / "plugins"`, `.parent.parent / "config" / "x.yaml"`.
  The top-level set is read from the tracked tree under test, never listed here.
NOT FLAGGED: a single hop (the module's own directory), and a climb joined to a name that is not a top-level
entry or that lands below the root (`.parent / "templates"` in the module's own package): a data file beside the
module, not a root.

Scope: non-test `.py` under `_ROOTS`. Entries in `ALLOWLIST` (repo_tests/root_constant_allowlist_18101.py)
may only shrink: a base-compare refuses growth, and an entry that stops matching fails until deleted.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_table, base_text
from repo_tests._reach import declare
from repo_tests.root_constant_allowlist_18101 import ALLOWLIST

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared", "pipeline-scripts", "scripts", "tools")
_ALLOWLIST_REL = "repo_tests/root_constant_allowlist_18101.py"
_PASSTHROUGH = frozenset({"resolve", "absolute", "expanduser", "abspath", "realpath"})
_WRAPPERS = frozenset({"Path", "PurePath", "str"})
_UNKNOWN_DEPTH = 99


def _call_name(call: ast.Call) -> str:
    return call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, "attr", "")


def _is_file_ref(node: ast.AST, tainted: frozenset[str]) -> bool:
    return isinstance(node, ast.Name) and (node.id == "__file__" or node.id in tainted)


def _climb_depth(node: ast.AST, tainted: frozenset[str]) -> int:
    """Hops above the file's own directory entry, 0 when *node* is not a pure climb from `__file__`."""
    while isinstance(node, ast.Call) and node.args and _call_name(node) in _WRAPPERS | _PASSTHROUGH:
        node = node.args[0]
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _PASSTHROUGH:
        node = node.func.value
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
        base, index = node.value.value, node.slice
        hops = index.value + 1 if isinstance(index, ast.Constant) and isinstance(index.value, int) else _UNKNOWN_DEPTH
        return hops if _is_rooted(base, tainted) else 0
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return _hop(node.value, tainted)
    if isinstance(node, ast.Call) and _call_name(node) == "dirname" and node.args:
        return _hop(node.args[0], tainted)
    return 0


def _hop(inner: ast.AST, tainted: frozenset[str]) -> int:
    below = _climb_depth(inner, tainted)
    return below + 1 if below else (1 if _is_rooted(inner, tainted) else 0)


def _is_rooted(node: ast.AST, tainted: frozenset[str]) -> bool:
    """True when *node* is `__file__`, a name bound from it, or a Path()/resolve() of one."""
    while isinstance(node, ast.Call) and (node.args or isinstance(node.func, ast.Attribute)):
        if node.args and _call_name(node) in _WRAPPERS | _PASSTHROUGH:
            node = node.args[0]
        elif isinstance(node.func, ast.Attribute) and node.func.attr in _PASSTHROUGH:
            node = node.func.value
        else:
            break
    return _is_file_ref(node, tainted)


def _targets(stmt: ast.stmt) -> tuple[list[str], ast.expr | None]:
    if isinstance(stmt, ast.Assign):
        return [t.id for t in stmt.targets if isinstance(t, ast.Name)], stmt.value
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return [stmt.target.id], stmt.value
    return [], None


def _split_join(value: ast.expr) -> tuple[ast.expr, str | None]:
    """`(climb, first joined segment)` for `climb / "a" / "b"`; the segment is None for a bare value."""
    first = None
    while isinstance(value, ast.BinOp) and isinstance(value.op, ast.Div):
        right = value.right
        first = right.value.split("/")[0] if isinstance(right, ast.Constant) and isinstance(right.value, str) else ""
        value = value.left
    return value, first


def _lands_at_root(rel: str, hops: int) -> bool:
    """True when climbing *hops* from the file's own directory reaches the repository root."""
    return hops - 1 == len(rel.split("/")) - 1


def _is_root_constant(value: ast.expr, rel: str, top_level: frozenset[str], tainted: frozenset[str]) -> bool:
    climb, first = _split_join(value)
    hops = _climb_depth(climb, tainted)
    if hops < 2:
        return False
    if first is None:
        return True
    return bool(first) and first in top_level and _lands_at_root(rel, hops)


def root_constants(source: str, rel: str = "", top_level: frozenset[str] = frozenset()) -> list[str]:
    """Names of module-level constants that derive a root from file depth.

    A bare climb of two or more hops is one. A climb joined to a name is one only when it lands on the
    repository root (given *rel*, the file's repo-relative path) and the first joined segment is a
    top-level entry of the tree (*top_level*); otherwise it locates a file beside the module.
    """
    tainted: set[str] = set()
    found: list[str] = []
    for stmt in parse_cache.parse(source).body:
        names, value = _targets(stmt)
        if value is None or not any(
            _is_file_ref(n, frozenset(tainted)) for n in ast.walk(value) if isinstance(n, ast.Name)
        ):
            continue
        if _is_root_constant(value, rel, top_level, frozenset(tainted)):
            found.extend(names)
        tainted.update(names)
    return found


def _top_level_names(root: Path) -> frozenset[str]:
    """First path component of every tracked file: the repository's top-level entries, read from the tree."""
    try:
        return frozenset(rel.split("/")[0] for rel in tracked_paths(root, "*"))
    except EmptyEnumeration:
        return frozenset()


def _is_test_support(rel: str) -> bool:
    """A test file by name, or anything under a `tests/` or `testkit/` directory (fixtures, loaders, helpers)."""
    *dirs, name = rel.split("/")
    return is_test_filename(name) or bool({"tests", "testkit"} & set(dirs))


def _population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if rel.endswith(".py") and not _is_test_support(rel)]


REACH = declare(
    "root-constant-depth-scan",
    discover=_population,
    what="non-test tracked python",
    roots=_ROOTS,
    floor=3876,  # pinned: a guard new in its PR cannot be measured at the base (#19676); 4176 live, mid-window
    growth=600,
)


@functools.lru_cache(maxsize=1)
def _detected() -> frozenset[str]:
    found = set()
    top = _top_level_names(repo_root())
    for rel in REACH.examined(repo_root()):
        text = (repo_root() / rel).read_text(encoding="utf-8")
        if "__file__" in text:
            found.update(f"{rel}::{name}" for name in root_constants(text, rel, top))
    return frozenset(found)


def test_no_new_module_level_depth_root() -> None:
    new = sorted(_detected() - set(ALLOWLIST))
    assert not new, (
        f"#18101 AC2: {new} count a root off their own file depth. Use `autobot_shared.paths.project_root()` "
        "(or `git_repo_root(Path(__file__).resolve().parent)` for a caller that runs git); an allow-list "
        "entry needs a real reason a standalone script cannot import it, and the list only shrinks."
    )


def test_every_allowlist_entry_still_matches_and_says_why() -> None:
    stale = sorted(set(ALLOWLIST) - _detected())
    assert not stale, f"#18101: allow-list entries that no longer match a depth root; delete them: {stale}"
    assert all(reason.strip() for reason in ALLOWLIST.values()), "an allow-list entry without a reason"


def test_the_allowlist_only_shrinks_against_the_base() -> None:
    if base_text(repo_root(), _ALLOWLIST_REL) is None:
        return  # new at the base: the list is being introduced, not raised
    base = base_table(repo_root(), (_ALLOWLIST_REL,), "ALLOWLIST")
    added = sorted(set(ALLOWLIST) - set(base))
    assert not added, f"#18101: allow-list entries added against the base: {added}. Convert the constant instead."


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        ("parents[1] root", "_R = Path(__file__).resolve().parents[1]\n", ["_R"]),
        ("parent chain", "_R = Path(__file__).parent.parent.parent\n", ["_R"]),
        ("annotated", "R: Path = pathlib.Path(__file__).resolve().parents[2]\n", ["R"]),
        ("dirname chain", "R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n", ["R"]),
        ("alias then climb", "_H = Path(__file__).resolve()\n_R = _H.parents[2]\nS = _H.parent.parent\n", ["_R", "S"]),
        ("a single hop is the module dir", "_D = Path(__file__).resolve().parent\n", []),
        ("parents[0] is the module dir", "_D = Path(__file__).resolve().parents[0]\n", []),
        ("a data file beside the module", 'Y = Path(__file__).parent.parent / "config" / "x.yaml"\n', []),
        ("canonical", "_R = project_root()\n", []),
        ("not from __file__", "_R = other.parents[3]\n_Q = Path(sys.argv[0]).parent.parent\n", []),
        ("inside a function", "def f():\n    return Path(__file__).parents[2]\n", []),
    ],
)
def test_the_detector_has_flagged_and_unflagged_controls(label: str, source: str, expected: list[str]) -> None:
    assert root_constants(source) == expected, label


_TOP = frozenset({"plugins", "config", "autobot-backend", "docs"})


@pytest.mark.parametrize(
    ("label", "rel", "source", "expected"),
    [
        (
            "the #18101 defect: parents[1] / plugins from autobot-backend/",
            "autobot-backend/plugin_paths.py",
            '_C = Path(__file__).resolve().parents[1] / "plugins"\n',
            ["_C"],
        ),
        (
            "parents[2] / config / x.yaml reaching the root",
            "autobot-backend/llm_shared/m.py",
            '_Y = Path(__file__).resolve().parents[2] / "config" / "x.yaml"\n',
            ["_Y"],
        ),
        (
            "parent chain joined to a top-level dir",
            "autobot-backend/utils/m.py",
            '_D = Path(__file__).parent.parent.parent / "docs"\n',
            ["_D"],
        ),
        (
            "package-local data file",
            "autobot-backend/pkg/m.py",
            '_T = Path(__file__).parent / "templates"\n',
            [],
        ),
        (
            "joined name that is not top-level",
            "autobot-backend/m.py",
            '_T = Path(__file__).resolve().parents[1] / "built_in_templates"\n',
            [],
        ),
        (
            "top-level name but the climb stops below the root",
            "autobot-backend/pkg/m.py",
            '_C = Path(__file__).resolve().parents[1] / "config"\n',
            [],
        ),
    ],
)
def test_a_climb_joined_to_a_root_level_name_is_flagged_only_when_it_lands_on_the_root(
    label: str, rel: str, source: str, expected: list[str]
) -> None:
    assert root_constants(source, rel, _TOP) == expected, label


def test_the_top_level_set_comes_from_the_tracked_tree() -> None:
    top = _top_level_names(repo_root())
    assert {"autobot-backend", "autobot_shared", "plugins"} <= top


def test_discovery_is_empty_on_an_empty_tree(tmp_path: Path) -> None:
    assert _population(tmp_path) == []
    assert _top_level_names(tmp_path) == frozenset()
