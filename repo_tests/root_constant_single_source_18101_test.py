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
import itertools
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_table, base_text
from repo_tests._reach import declare
from repo_tests.root_constant_allowlist_18101 import ALLOWLIST, WIDENED_ALLOWLIST, WIDENED_CEILING

from autobot_shared.isolated_git import isolated_git_env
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


def _unwrap(node: ast.AST) -> ast.AST:
    """Strip `Path(...)`/`str(...)` wrappers and `.resolve()`-style calls, which do not move the path."""
    while isinstance(node, ast.Call):
        if node.args and _call_name(node) in _WRAPPERS | _PASSTHROUGH:
            node = node.args[0]
        elif isinstance(node.func, ast.Attribute) and node.func.attr in _PASSTHROUGH:
            node = node.func.value
        else:
            break
    return node


def _is_dotdot(arg: ast.expr) -> bool:
    return isinstance(arg, ast.Constant) and arg.value == ".."


def _dotdot_climb(node: ast.AST) -> tuple[ast.expr, int] | None:
    """`(base, n)` for a climb spelled with ".." segments: `base / ".."`, `join(base, "..", ..)`, `base.joinpath("..")`."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and _is_dotdot(node.right):
        return node.left, 1
    if not isinstance(node, ast.Call) or not node.args:
        return None
    if _call_name(node) == "join" and len(node.args) > 1 and _is_dotdot(node.args[1]):
        return node.args[0], sum(1 for _ in itertools.takewhile(_is_dotdot, node.args[1:]))
    if _call_name(node) == "joinpath" and isinstance(node.func, ast.Attribute) and _is_dotdot(node.args[0]):
        return node.func.value, sum(1 for _ in itertools.takewhile(_is_dotdot, node.args))
    return None


def _hops(node: ast.AST, depths: dict[str, int]) -> int | None:
    """Hops *node* sits above the file itself (`__file__` is 0, its directory 1), None when not a climb from it.

    A name bound earlier from `__file__` carries the hops it was bound with, so `_D = Path(__file__).parent`
    then `_D.parent` is 2 and `_D.parents[1]` is 3.
    """
    node = _unwrap(node)
    if isinstance(node, ast.Name):
        return 0 if node.id == "__file__" else depths.get(node.id)
    if (dotdots := _dotdot_climb(node)) is not None:
        below = _hops(dotdots[0], depths)
        return None if below is None else below + dotdots[1]
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        below = _hops(node.value, depths)
    elif isinstance(node, ast.Call) and _call_name(node) == "dirname" and node.args:
        below = _hops(node.args[0], depths)
    elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
        below, index = _hops(node.value.value, depths), node.slice
        step = index.value if isinstance(index, ast.Constant) and isinstance(index.value, int) else _UNKNOWN_DEPTH
        return None if below is None else below + step + 1
    else:
        return None
    return None if below is None else below + 1


def _targets(stmt: ast.stmt) -> tuple[list[str], ast.expr | None]:
    if isinstance(stmt, ast.Assign):
        return [t.id for t in stmt.targets if isinstance(t, ast.Name)], stmt.value
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return [stmt.target.id], stmt.value
    return [], None


def _segment(arg: ast.expr) -> str:
    """First path component of a literal joined segment, "" for anything that is not a string literal."""
    return arg.value.split("/")[0] if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else ""


def _split_after_dotdots(value: ast.expr, count: int) -> tuple[ast.expr, str] | None:
    """A ".." run is a climb (`_hops`), not a joined name; only a name AFTER it is a join: `join(b, "..", "config")`."""
    if not isinstance(value, ast.Call):
        return None  # `base / ".." / "x"`: the outer `/ "x"` layer was already split off
    start = 1 if _call_name(value) == "join" else 0  # joinpath: the base is the receiver, not an argument
    if len(value.args) <= start + count:
        return None
    return ast.Call(func=value.func, args=value.args[: start + count], keywords=[]), _segment(value.args[start + count])


def _join_step(value: ast.expr) -> tuple[ast.expr, str] | None:
    """One join layer: `base / "a"`, `os.path.join(base, "a")` or `base.joinpath("a")` -> (base, first segment)."""
    if (dotdots := _dotdot_climb(value)) is not None:
        return _split_after_dotdots(value, dotdots[1])
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Div):
        return value.left, _segment(value.right)
    if isinstance(value, ast.Call) and value.args:
        if _call_name(value) == "join" and len(value.args) > 1:
            return value.args[0], _segment(value.args[1])
        if _call_name(value) == "joinpath" and isinstance(value.func, ast.Attribute):
            return value.func.value, _segment(value.args[0])
    return None


def _split_join(value: ast.expr) -> tuple[ast.expr, str | None]:
    """`(climb, first joined segment)`; the segment is None for a bare value. The innermost join wins."""
    first = None
    while (step := _join_step(value)) is not None:
        value, first = step
    return value, first


def _lands_at_root(rel: str, hops: int) -> bool:
    """True when climbing *hops* from the file itself reaches the repository root."""
    return hops - 1 == len(rel.split("/")) - 1


def _is_root_constant(value: ast.expr, rel: str, top_level: frozenset[str], depths: dict[str, int]) -> bool:
    climb, first = _split_join(value)
    hops = _hops(climb, depths)
    if hops is None or hops < 2:
        return False
    if first is None:
        return True
    if isinstance(_unwrap(climb), ast.Name):
        return False  # `ROOT / "x"`: the alias is judged where it is bound, not once more per use
    return bool(first) and first in top_level and _lands_at_root(rel, hops)


def _children(stmt: ast.stmt) -> list[ast.stmt]:
    """Statements nested directly inside *stmt*'s `body`/`orelse`/`finalbody`/`except` blocks."""
    out: list[ast.stmt] = []
    for field in ("body", "handlers", "orelse", "finalbody"):
        for inner in getattr(stmt, field, None) or []:
            out.extend(inner.body if isinstance(inner, ast.ExceptHandler) else [inner])
    return out


def _module_assignments(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Statements at module level, including those nested in `try`/`if`/`with`/loops; never def or class bodies."""
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield stmt
        yield from _module_assignments(_children(stmt))


def _bind(depths: dict[str, int], stmt: ast.stmt) -> None:
    """Record the hops of a name bound to an unjoined `__file__` climb (`_D = Path(__file__).parent`)."""
    names, value = _targets(stmt)
    if value is None:
        return
    climb, first = _split_join(value)
    hops = _hops(climb, depths) if first is None else None
    if hops is not None:
        depths.update({n: hops for n in names})


def _module_walk(source: str) -> Iterator[tuple[ast.stmt, dict[str, int]]]:
    """Module-level statements with the `__file__`-derived names bound BEFORE each one (name -> hops)."""
    depths: dict[str, int] = {}
    for stmt in _module_assignments(parse_cache.parse(source).body):
        yield stmt, depths
        _bind(depths, stmt)


def module_depths(source: str) -> dict[str, int]:
    """Every module-level name bound to a `__file__` climb, with its hops (what a function body inherits)."""
    depths: dict[str, int] = {}
    for _stmt, depths in _module_walk(source):
        pass
    return depths


def bound_hops(assigns: list[ast.Assign], seed: dict[str, int]) -> dict[str, int]:
    """*seed* extended with the names *assigns* bind to a `__file__` climb, in source order."""
    depths = dict(seed)
    for stmt in sorted(assigns, key=lambda a: a.lineno):
        _bind(depths, stmt)
    return depths


def root_constants(source: str, rel: str = "", top_level: frozenset[str] = frozenset()) -> list[str]:
    """Names of module-level constants that derive a root from file depth.

    A bare climb of two or more hops is one. A climb joined to a name is one only when it lands on the
    repository root (given *rel*, the file's repo-relative path) and the first joined segment is a
    top-level entry of the tree (*top_level*); otherwise it locates a file beside the module.
    """
    found: list[str] = []
    for stmt, depths in _module_walk(source):
        names, value = _targets(stmt)
        if value is not None and _is_root_constant(value, rel, top_level, depths):
            found.extend(names)
    return found


def is_root_climb(node: ast.AST, rel: str, depths: dict[str, int]) -> bool:
    """True when this ONE node is a `__file__` climb operation that lands on the repository root.

    Only a climb operation counts (`.parents[N]`, `.parent`, `dirname`), never a bare name bound to one: that
    alias is judged where it is bound, so `sys.path.insert(0, str(ROOT))` is not a second hit.
    """
    if not isinstance(node, (ast.Subscript, ast.Attribute, ast.Call, ast.BinOp)) or isinstance(_unwrap(node), ast.Name):
        return False
    hops = _hops(node, depths)
    return hops is not None and hops >= 2 and _lands_at_root(rel, hops)


def climb_lands_at_root(node: ast.AST, rel: str, depths: dict[str, int]) -> bool:
    """True when *node* or anything inside it is a root-landing `__file__` climb (see `is_root_climb`)."""
    return any(is_root_climb(sub, rel, depths) for sub in ast.walk(node))


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


def _expression_site(stmt: ast.stmt) -> tuple[str, ast.expr] | None:
    """(label, expression) for a statement whose EXPRESSION, not an assigned value, may carry a climb."""
    if isinstance(stmt, ast.Expr):
        value = stmt.value
        return (_dotted(value.func) if isinstance(value, ast.Call) else "") or "expr", value
    if isinstance(stmt, (ast.If, ast.While)):
        return f"{type(stmt).__name__.lower()}-test", stmt.test
    if isinstance(stmt, (ast.For, ast.AsyncFor)):
        return "for-iter", stmt.iter
    if isinstance(stmt, ast.AugAssign):
        return f"{_dotted(stmt.target)}+=", stmt.value
    if isinstance(stmt, ast.Assign) and any(isinstance(t, (ast.Subscript, ast.Attribute)) for t in stmt.targets):
        target = next(t for t in stmt.targets if isinstance(t, (ast.Subscript, ast.Attribute)))
        return (
            _dotted(target.value) + "[]" if isinstance(target, ast.Subscript) else _dotted(target)
        ) + "=", stmt.value
    return None


def statement_climbs(source: str, rel: str) -> list[str]:
    """Labels of module-level statements whose expression climbs from `__file__` to the repository root.

    The bootstrap spelling `sys.path.insert(0, str(Path(__file__).resolve().parents[N]))` is an expression
    statement, and `if`/`for` tests and iterators carry the same climb: none of them binds a name, so the
    constant detector never saw them (#18101 AC2). The label is the callee (`sys.path.insert`) or the clause.
    """
    found = []
    for stmt, depths in _module_walk(source):
        site = _expression_site(stmt)
        if site is not None and climb_lands_at_root(site[1], rel, depths):
            found.append(site[0])
    return found


def indexed(labels: list[str]) -> list[str]:
    """`label#N`, N counting that label's occurrences in the file from 1: two climbs in one file stay two ledger keys."""
    seen: dict[str, int] = {}
    out = []
    for label in labels:
        seen[label] = seen.get(label, 0) + 1
        out.append(f"{label}#{seen[label]}")
    return out


def _top_level_names(root: Path) -> frozenset[str]:
    """First path component of every tracked file: the repository's top-level entries, read from the tree."""
    try:
        return frozenset(rel.split("/")[0] for rel in tracked_paths(root, "*"))
    except EmptyEnumeration:
        return frozenset()


def _population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if rel.endswith(".py") and not is_test_filename(rel.rsplit("/", 1)[-1])]


REACH = declare(
    "root-constant-depth-scan",
    discover=_population,
    what="non-test tracked python",
    roots=_ROOTS,
    floor=4044,  # pinned: 4344 live once testkit/ and tests/ helpers are in (#18101); window 3744..4344, mid-window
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
            found.update(f"{rel}::{label}" for label in indexed(statement_climbs(text, rel)))
    return frozenset(found)


def test_no_new_module_level_depth_root() -> None:
    new = sorted(_detected() - set(ALLOWLIST) - set(WIDENED_ALLOWLIST))
    assert not new, (
        f"#18101 AC2: {new} count a root off their own file depth (a constant, or a statement such as "
        "`sys.path.insert(0, str(Path(__file__).parents[N]))`). Use `autobot_shared.paths.project_root()` "
        "(or `git_repo_root(Path(__file__).resolve().parent)` for a caller that runs git); an allow-list "
        "entry needs a real reason a standalone script cannot import it, and the list only shrinks."
    )


def test_every_allowlist_entry_still_matches_and_says_why() -> None:
    both = {**ALLOWLIST, **WIDENED_ALLOWLIST}
    assert len(both) == len(ALLOWLIST) + len(WIDENED_ALLOWLIST), "an entry is in both ledgers"
    stale = sorted(set(both) - _detected())
    assert not stale, f"#18101: allow-list entries that no longer match a depth root; delete them: {stale}"
    assert all(reason.strip() for reason in both.values()), "an allow-list entry without a reason"


def test_the_widened_ledger_is_frozen_at_its_exact_size_and_never_rises_over_the_base() -> None:
    assert len(WIDENED_ALLOWLIST) <= WIDENED_CEILING, "the widened ledger grew past its ceiling"
    assert len(WIDENED_ALLOWLIST) == WIDENED_CEILING, f"lower WIDENED_CEILING to {len(WIDENED_ALLOWLIST)}"
    base = base_table(repo_root(), (_ALLOWLIST_REL,), "WIDENED_ALLOWLIST", absent_as_empty=True)
    if base:  # the table is introduced by #18101 AC2; once the base has it, nothing may be added
        assert not sorted(set(WIDENED_ALLOWLIST) - set(base)), "entries added to the widened ledger against the base"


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
        ("dirname joined to '..' is two hops", 'R = os.path.join(os.path.dirname(__file__), "..")\n', ["R"]),
        ("a parent joined to '..' is two hops", 'R = (Path(__file__).resolve().parent / "..").resolve()\n', ["R"]),
        ("a '..' chain is one hop each", 'R = Path(__file__).parent / ".." / ".."\n', ["R"]),
        ("one hop plus a name is the module dir", 'D = os.path.join(os.path.dirname(__file__), "lib")\n', []),
        ("a name bound to the dir, climbed once", "_D = Path(__file__).resolve().parent\nR = _D.parent\n", ["R"]),
        ("a name bound to the dir, parents[1] is three hops", "_D = Path(__file__).parent\nQ = _D.parents[1]\n", ["Q"]),
        ("a name bound to the dir, joined: judged where bound", "_D = Path(__file__).parent\nC = _D / 'x'\n", []),
        ("alias root then join: the alias is the one hit", "R = Path(__file__).parents[1]\nC = R / 'plugins'\n", ["R"]),
        (
            "inside try",
            "try:\n    X = Path(__file__).parents[3]\n" "except OSError:\n    Y = Path(__file__).parents[2]\n",
            ["X", "Y"],
        ),
        (
            "inside if",
            "if True:\n    A = Path(__file__).parents[2]\n" "else:\n    B = Path(__file__).parents[2]\n",
            ["A", "B"],
        ),
        ("inside with", "with ctx():\n    C = Path(__file__).parents[2]\n", ["C"]),
        ("inside a class body", "class K:\n    A = Path(__file__).parents[2]\n", []),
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
            "os.path.join of a dirname chain",
            "autobot-backend/m.py",
            '_P = os.path.join(os.path.dirname(os.path.dirname(__file__)), "plugins")\n',
            ["_P"],
        ),
        (
            ".joinpath on a climb",
            "autobot-backend/m.py",
            '_P = Path(__file__).resolve().parents[1].joinpath("plugins")\n',
            ["_P"],
        ),
        (
            "'..' spelling joined to a top-level dir, landing on the root",
            "autobot-backend/m.py",
            '_P = os.path.join(os.path.dirname(__file__), "..", "plugins")\n',
            ["_P"],
        ),
        (
            "'..' spelling joined to a name that is not top-level",
            "autobot-backend/m.py",
            '_P = os.path.join(os.path.dirname(__file__), "..", "templates")\n',
            [],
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


_STMT_ROOT = "scripts/x.py"  # one directory deep: a two-hop climb lands on the repository root


@pytest.mark.parametrize(
    ("label", "rel", "source", "expected"),
    [
        (
            "known-bad: the sys.path bootstrap",
            _STMT_ROOT,
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n",
            ["sys.path.insert"],
        ),
        (
            "known-bad: the .parent.parent spelling",
            _STMT_ROOT,
            "sys.path.insert(0, str(Path(__file__).resolve().parent.parent))\n",
            ["sys.path.insert"],
        ),
        (
            "known-bad: dirname chain",
            _STMT_ROOT,
            "sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n",
            ["sys.path.insert"],
        ),
        (
            "known-bad: an if test",
            _STMT_ROOT,
            "if str(Path(__file__).resolve().parents[1]) not in sys.path:\n    pass\n",
            ["if-test"],
        ),
        (
            "known-bad: a for iterator, through an alias of __file__",
            _STMT_ROOT,
            "_S = Path(__file__).resolve()\nfor _p in (str(_S.parents[1]),):\n    pass\n",
            ["for-iter"],
        ),
        (
            "known-bad: inside an if body",
            _STMT_ROOT,
            "if True:\n    sys.path.insert(0, str(Path(__file__).parents[1]))\n",
            ["sys.path.insert"],
        ),
        (
            "known-good: canonical call",
            _STMT_ROOT,
            "sys.path.insert(0, str(project_root()))\n",
            [],
        ),
        (
            "known-good: the module's own directory (one hop)",
            _STMT_ROOT,
            "sys.path.insert(0, str(Path(__file__).resolve().parent))\n",
            [],
        ),
        (
            "known-good: a climb that stops below the root",
            "autobot-backend/api/x.py",
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n",
            [],
        ),
        (
            "known-good: a bound alias is judged where it is bound",
            _STMT_ROOT,
            "_R = Path(__file__).resolve().parents[1]\nsys.path.insert(0, str(_R))\n",
            [],
        ),
        (
            "known-good: inside a function",
            _STMT_ROOT,
            "def f():\n    sys.path.insert(0, str(Path(__file__).parents[1]))\n",
            [],
        ),
    ],
)
def test_the_statement_detector_has_known_bad_and_known_good_controls(
    label: str, rel: str, source: str, expected: list[str]
) -> None:
    assert statement_climbs(source, rel) == expected, label


def test_testkit_and_non_test_helpers_are_in_the_population_and_only_test_filenames_are_out() -> None:
    pop = set(_population(repo_root()))
    assert "autobot-backend/testkit/tts_worker_template.py" in pop
    assert not any(is_test_filename(rel.rsplit("/", 1)[-1]) for rel in pop)


def test_a_name_bound_to_the_dir_carries_its_hops() -> None:
    depths = {"_D": 1}
    for expr, hops in (("_D.parent", 2), ("_D.parents[1]", 3), ("_D", 1), ("Path(__file__).parents[1]", 2)):
        assert _hops(parse_cache.parse(expr, mode="eval").body, depths) == hops, expr
    assert _hops(parse_cache.parse("other.parent", mode="eval").body, depths) is None


def test_the_top_level_set_comes_from_the_tracked_tree() -> None:
    top = _top_level_names(repo_root())
    assert {"autobot-backend", "autobot_shared", "plugins"} <= top


def test_discovery_is_empty_on_an_empty_tree(tmp_path: Path) -> None:
    """An initialised, empty repository: the sweep runs and finds nothing (as `reach_declarations_test.empty_repo`).

    A bare directory is not this -- `git ls-files` fails there with `GitEnumerationFailed`, which the guard is
    right to let through, because a git failure must never read as an empty population.
    """
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True, capture_output=True, env=isolated_git_env())
    assert _population(tmp_path) == []
    assert _top_level_names(tmp_path) == frozenset()
