# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which `.glob`/`.rglob` patterns walk a temporary directory, not the repo (#22684, #15900).

Split out of ``glob_declared_reads_15900_test.py`` so that file stays under the 600-line ceiling. A
pattern walked from a pytest temporary-directory fixture reads a tree the test built, so it declares no
repo read. Every rule here fails closed: anything not provably temp-rooted stays a declaration.
"""

from __future__ import annotations

import ast

from repo_tests._nosec_b615_scan import scope_nodes

#: pytest's temporary-directory fixtures. A glob walked from one of them reads a tree the test built,
#: never the repository, so it declares no repo read -- whatever its pattern says.
_TEMP_DIR_ROOTS = frozenset({"tmp_path", "tmpdir", "tmp_path_factory"})


#: Path methods and attributes whose result stays under the receiver's tree (`parent` stays under pytest's
#: base temp dir). Anything else -- `cwd()`, `home()`, an unknown method -- may leave it, so it is not followed.
_PATH_PRESERVING_METHODS = frozenset(
    {"joinpath", "resolve", "absolute", "expanduser", "with_name", "with_suffix", "mktemp", "getbasetemp"}
)
_PATH_PRESERVING_ATTRS = frozenset({"parent", "parents"})


def _is_literal_segment(expr: ast.expr) -> bool:
    """A relative string constant: `tmp_path / "a"` stays under `tmp_path`.

    `tmp_path / REPO_ROOT`, an absolute `"/etc"` (pathlib replaces the left side) and a `..` segment may
    leave the temp tree, so none of them counts as staying put (fail closed).
    """
    if not (isinstance(expr, ast.Constant) and isinstance(expr.value, str)):
        return False
    return not expr.value.startswith(("/", "~")) and ".." not in expr.value.split("/")


def _is_near_parents_index(expr: ast.Subscript) -> bool:
    """`<x>.parents[0]` / `<x>.parents[1]` only: an int-constant index of 0 or 1.

    A negative index (`parents[-1]` is the filesystem root), a larger one, a slice or a non-constant index
    may leave the temp tree, so none of them counts as staying put (fail closed).
    """
    index = expr.slice
    if not (isinstance(expr.value, ast.Attribute) and expr.value.attr == "parents"):
        return False
    return isinstance(index, ast.Constant) and type(index.value) is int and index.value in (0, 1)


def _root_name(expr: ast.expr) -> str | None:
    """The name a path expression starts from: `repo / "x"`, `repo.parent`, `tmp_path.joinpath("a")`.

    A `/` or a method call is followed only when every argument is a string constant: an absolute
    right-hand side (`tmp_path / REPO_ROOT`) replaces the left one, so it never counts as staying put.
    """
    while not isinstance(expr, ast.Name):
        if isinstance(expr, ast.Attribute) and expr.attr in _PATH_PRESERVING_ATTRS:
            expr = expr.value
        elif isinstance(expr, ast.Subscript) and _is_near_parents_index(expr):
            expr = expr.value  # `tmp_path.parents[0]`: the attribute is checked on the next turn
        elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div) and _is_literal_segment(expr.right):
            expr = expr.left
        elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and not expr.keywords:
            if expr.func.attr not in _PATH_PRESERVING_METHODS or not all(_is_literal_segment(a) for a in expr.args):
                return None
            expr = expr.func.value
        else:
            return None
    return expr.id


def _binding_counts(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, int]:
    """How often each name is bound in *func*'s own scope, by any binding form, parameters included."""
    args = func.args
    params = [*args.posonlyargs, *args.args, *args.kwonlyargs, *filter(None, (args.vararg, args.kwarg))]
    counts: dict[str, int] = {}
    for name in [a.arg for a in params] + [n.id for n in scope_nodes(func) if _is_store(n)]:
        counts[name] = counts.get(name, 0) + 1
    for node in scope_nodes(func):
        for name in _other_bound_names(node):
            counts[name] = counts.get(name, 0) + 1
    return counts


def _is_store(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del))


def _other_bound_names(node: ast.AST) -> list[str]:
    """Names bound without a `Name` store: imports, `except ... as`, `global`/`nonlocal`, defs, `case` captures."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [(a.asname or a.name).split(".")[0] for a in node.names]
    if isinstance(node, ast.ExceptHandler) and node.name:
        return [node.name]
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
        return [node.name]
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [node.rest]
    return []


def _temp_dir_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names in *func* that can only hold a directory under a temporary-directory fixture.

    A fixture counts only as a parameter of *func*; an alias only when it is bound exactly once, by a
    plain assignment rooted at a temp name. Any second binding (reassignment, loop, `with`, import)
    makes the name untrusted, so a glob through it stays a declaration (fail closed).
    """
    counts = _binding_counts(func)
    params = {a.arg for a in [*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs]}
    names = {n for n in _TEMP_DIR_ROOTS & params if counts.get(n) == 1}
    binds = [n for n in scope_nodes(func) if isinstance(n, ast.Assign) and len(n.targets) == 1]
    binds = [(n.targets[0].id, n.value) for n in binds if isinstance(n.targets[0], ast.Name)]
    grew = True
    while grew:
        added = {name for name, value in binds if name not in names and counts.get(name) == 1}
        added = {name for name in added if _root_name(dict(binds)[name]) in names}
        names |= added
        grew = bool(added)
    return names


def temp_dir_glob_patterns(tree: ast.AST) -> set[int]:
    """`id()` of every pattern constant passed to a `.glob`/`.rglob` walked from a temporary directory."""
    patterns: set[int] = set()
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        temp = _temp_dir_names(func)
        for call in scope_nodes(func):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.args):
                continue
            if call.func.attr in {"glob", "rglob"} and _root_name(call.func.value) in temp:
                patterns.add(id(call.args[0]))
    return patterns
