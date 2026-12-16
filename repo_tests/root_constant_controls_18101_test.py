# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Flagged and unflagged controls for the module-level root-constant detector (#18101 AC2).

Moved out of ``root_constant_single_source_18101_test.py`` so that file stays under the 600-line ceiling.
"""

from __future__ import annotations

import ast

import pytest
from repo_tests import root_constant_allowlist_18101 as allow
from repo_tests._paths import repo_root
from repo_tests.root_constant_allowlist_18101 import ROOTS_ALLOWLIST, WIDENED_ALLOWLIST
from repo_tests.root_constant_single_source_18101_test import root_constants

from tools.lint import _parse_cache as parse_cache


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


# --- A bootstrap constant is only ever read to put a directory on sys.path (#18101 part B) -----------------------
#
# A ledgered `_BOOT_*` constant exists because the script cannot import `autobot_shared` yet. Once it can, every
# other path is `project_root()`. So the constant may be read in exactly two ways: (a) a `sys.path` mutation (insert,
# append, `+=`, slice or whole assignment, an `if ... not in sys.path` test, or the iterable of a `for` whose body
# only mutates `sys.path`), or (b) deriving another name that is itself read only that way.

_BOOT_TAGS = ("_BOOT_ROOT", "_BOOT_SIBLING", "_BOOT_ORDER")


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


def _is_path_test(test: ast.expr) -> bool:
    return isinstance(test, ast.Compare) and any(
        isinstance(op, (ast.In, ast.NotIn)) and _dotted(c) == "sys.path" for op, c in zip(test.ops, test.comparators)
    )


def _mutates_path_only(body: list[ast.stmt]) -> bool:
    for stmt in body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            ok = _dotted(stmt.value.func).startswith("sys.path.")
        elif isinstance(stmt, ast.If):
            ok = _is_path_test(stmt.test) and _mutates_path_only(stmt.body) and _mutates_path_only(stmt.orelse)
        else:
            ok = _writes_path(stmt)
        if not ok:
            return False
    return True


def _writes_path(stmt: ast.stmt) -> bool:
    targets = [stmt.target] if isinstance(stmt, ast.AugAssign) else getattr(stmt, "targets", [])
    return bool(targets) and all(_dotted(t.value if isinstance(t, ast.Subscript) else t) == "sys.path" for t in targets)


_PURE_WRAPPERS = {"Path", "PurePath", "str", "pathlib.Path", "pathlib.PurePath"}
_PURE_METHODS = {"resolve", "absolute", "joinpath", "as_posix"}


def _pure_call(call: ast.Call) -> bool:
    """A path wrapper that only builds a value: it does not act on the filesystem.

    The method allowance matches on the method name alone, on any receiver: it relies on the
    tainted name being a path, which is what every ledgered bootstrap constant is.
    """
    name = _dotted(call.func)
    return name in _PURE_WRAPPERS or name.startswith("os.path.") or name.rpartition(".")[2] in _PURE_METHODS


def _allowed_read(chain: list[ast.AST]) -> bool:
    """True when this read sits inside a `sys.path` mutation or test, a `for` that only mutates it, or run_path."""
    for node in chain:
        if isinstance(node, ast.Call) and _dotted(node.func).startswith(("sys.path.", "runpy.run_path")):
            return True
        if isinstance(node, ast.Compare) and _is_path_test(node):
            return True
        if isinstance(node, (ast.AugAssign, ast.Assign)) and _writes_path(node):
            return True
        if isinstance(node, ast.For) and _mutates_path_only(node.body):
            return True
    return False


def _derivation_targets(node: ast.AST) -> list[str] | None:
    """The names an `x = ...` or `x: T = ...` binds, or None when it is not a plain-name binding."""
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        return [node.target.id]
    if isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
        return [t.id for t in node.targets]
    return None


def _tainted(tree: ast.AST, name: str) -> set[str]:
    """*name* plus every name assigned from an expression that reads a tainted name (to a fixed point)."""
    tainted, grew = {name}, True
    while grew:  # (b): `x = f(tainted)` makes x tainted; x is then judged by the same rule
        grew = False
        for node in ast.walk(tree):
            if (targets := _derivation_targets(node)) is not None:
                reads = {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)}
                new = set(targets) - tainted
                if reads & tainted and new:
                    tainted |= new
                    grew = True
    return tainted


def _pure_derivation(node: ast.AST) -> bool:
    """`x = <pure path expression>`: judged where x is read, not here. A side-effect call is not pure."""
    if _derivation_targets(node) is None:
        return False
    calls = [n for n in ast.walk(node.value) if isinstance(n, ast.Call)]
    return not _writes_path(node) and all(_pure_call(c) for c in calls)


def bootstrap_misreads(source: str, name: str) -> list[int]:
    """Line numbers where *name* (or a name derived from it) is read for anything but a `sys.path` mutation."""
    tree = parse_cache.parse(source)
    parent = {id(c): p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    tainted = _tainted(tree, name)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in tainted and isinstance(node.ctx, ast.Load):
            chain, cur = [], node
            while id(cur) in parent:
                cur = parent[id(cur)]
                chain.append(cur)
            assign = next((c for c in chain if isinstance(c, (ast.Assign, ast.AnnAssign))), None)
            if assign is not None and _pure_derivation(assign):
                continue
            if not _allowed_read(chain):
                bad.append(node.lineno)
    return sorted(set(bad))


def _tagged_constants() -> list[tuple[str, str]]:
    ledgers = {**WIDENED_ALLOWLIST, **ROOTS_ALLOWLIST}
    tags = {getattr(allow, tag) for tag in _BOOT_TAGS}
    out = []
    for key, reason in ledgers.items():
        rel, _, name = key.partition("::")
        # Keys with `#` are `sys.path.insert#N` statement entries, not constants: there is no name to read-check.
        if "#" in name:
            continue
        # `_BARE` is checked only for `_ENTRY_POINT` (a runpy trampoline); other `_BARE` constants are file anchors.
        if reason in tags or (reason == allow._BARE and name == "_ENTRY_POINT"):
            out.append((rel, name))
    return sorted(out)


def test_the_tagged_bootstrap_constants_are_only_read_to_mutate_sys_path() -> None:
    assert _tagged_constants(), "the guard found no tagged constant to check; it would pass vacuously"
    misread = {}
    for rel, name in _tagged_constants():
        lines = bootstrap_misreads((repo_root() / rel).read_text(encoding="utf-8"), name)
        if lines:
            misread[f"{rel}::{name}"] = lines
    assert not misread, (
        f"#18101: a bootstrap constant is read for something other than a sys.path mutation (file::name -> lines): "
        f"{misread}. Once autobot_shared is importable, use `project_root()` for the path."
    )


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        (
            "bad: the constant is used for a file path",
            "R = Path(__file__).parents[2]\nsys.path.insert(0, str(R))\nF = R / 'x'\nopen(F)\n",
            [4],
        ),
        ("bad: read inside a function", "R = 1\ndef f():\n    return open(R)\n", [3]),
        ("good: insert only", "R = 1\nsys.path.insert(0, str(R))\n", []),
        ("good: derived for the insert", "R = 1\nB = R / 'b'\nsys.path.insert(0, str(B))\n", []),
        ("bad: derived, then used as a path", "R = 1\nB = R / 'b'\nF = B / 'c'\nopen(F)\n", [4]),
        ("good: guarded insert", "R = 1\nif str(R) not in sys.path:\n    sys.path.insert(0, str(R))\n", []),
        (
            "good: for over the roots, body only mutates sys.path",
            "R = 1\nfor r in (R / 'b', R):\n    if str(r) not in sys.path:\n        sys.path.insert(0, str(r))\n",
            [],
        ),
        ("bad: for whose body does more", "R = 1\nfor r in (R,):\n    sys.path.insert(0, str(r))\n    use(r)\n", [2]),
        ("bad: assigned side-effect call", "R = 1\n_ = shutil.rmtree(R)\n", [2]),
        ("bad: assigned read call", "R = 1\ndata = open(R).read()\n", [2]),
        ("bad: pure method then side effect", "R = 1\nx = R.joinpath('a').unlink()\n", [2]),
        ("good: an annotated Path(R) derivation", "R = 1\nB: Path = Path(R)\nsys.path.insert(0, str(B))\n", []),
        ("bad: an annotated derivation read as data", "R = 1\nB: Path = Path(R)\nopen(B)\n", [3]),
        ("good: a Path(R) derivation is still allowed", "R = 1\nB = Path(R)\nsys.path.insert(0, str(B))\n", []),
        ("good: runpy.run_path(<const>) is a read", "E = 1\nrunpy.run_path(str(E), run_name='__main__')\n", []),
        ("good: += and slice assignment", "R = 1\nsys.path += [str(R)]\nsys.path[:0] = [str(R)]\n", []),
    ],
)
def test_the_bootstrap_read_detector_has_known_bad_and_known_good_controls(
    label: str, source: str, expected: list[int]
) -> None:
    assert bootstrap_misreads(source, "R") == expected, label
