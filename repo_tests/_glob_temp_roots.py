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

from autobot_shared.ast_own_scope import scope_nodes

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


#: How many directories above the fixture a path may climb and still count as temporary. pytest's layout is
#: `<base>/pytest-of-<user>/pytest-<n>/<test>`, so two steps stay inside it and a third reaches the shared base,
#: which holds other trees (a sibling checkout). The climb is summed over the whole expression and through aliases.
_MAX_ASCENT = 2


def _root_and_ascent(expr: ast.expr) -> tuple[str, int] | None:
    """The name a path expression starts from and how far up it climbs: `repo / "x"`, `repo.parent`.

    A `/` or a method call is followed only when every argument is a string constant: an absolute
    right-hand side (`tmp_path / REPO_ROOT`) replaces the left one, so it never counts as staying put.
    Each `.parent` / `.parents[i]` adds its steps to the climb (`parents[i]` is `i + 1` steps).
    """
    ascent = 0
    while not isinstance(expr, ast.Name):
        if isinstance(expr, ast.Attribute) and expr.attr in _PATH_PRESERVING_ATTRS:
            ascent += expr.attr == "parent"
            expr = expr.value
        elif isinstance(expr, ast.Subscript) and _is_near_parents_index(expr):
            ascent += expr.slice.value + 1  # type: ignore[attr-defined]  # an int constant, per the check
            expr = expr.value
        elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div) and _is_literal_segment(expr.right):
            expr = expr.left
        elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and not expr.keywords:
            if expr.func.attr not in _PATH_PRESERVING_METHODS or not all(_is_literal_segment(a) for a in expr.args):
                return None
            expr = expr.func.value
        else:
            return None
    return expr.id, ascent


def _is_temp_rooted(expr: ast.expr, temp: dict[str, int]) -> bool:
    """Whether *expr* starts from a temp name and climbs no higher than `_MAX_ASCENT` in total."""
    root = _root_and_ascent(expr)
    return root is not None and root[0] in temp and temp[root[0]] + root[1] <= _MAX_ASCENT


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
    for node in ast.walk(func):  # a nested `nonlocal r` rebinds this scope's `r` from outside `scope_nodes`
        if isinstance(node, ast.Nonlocal):
            for name in node.names:
                counts[name] = counts.get(name, 0) + 2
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


def _is_pytest_entry(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """A test or a fixture: the only functions pytest itself calls, so its fixture parameters are injected.

    A helper that merely names a parameter `tmp_path` gets whatever its caller passes, which may be the repo.
    """
    if func.name.startswith("test"):
        return True
    return any("fixture" in ast.unparse(d) for d in func.decorator_list)


def _temp_dir_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, int]:
    """Names in *func* that can only hold a directory under a temporary-directory fixture, with their climb.

    A fixture counts only as a parameter of a pytest test or fixture; an alias only when it is bound exactly
    once, by a plain assignment rooted at a temp name. Any second binding (reassignment, loop, `with`, import,
    a nested `nonlocal`) makes the name untrusted, so a glob through it stays a declaration (fail closed).
    """
    counts = _binding_counts(func)
    params = {a.arg for a in [*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs]}
    fixtures = _TEMP_DIR_ROOTS & params if _is_pytest_entry(func) else set()
    names = {n: 0 for n in fixtures if counts.get(n) == 1}
    binds = [n for n in scope_nodes(func) if isinstance(n, ast.Assign) and len(n.targets) == 1]
    binds = [(n.targets[0].id, n.value) for n in binds if isinstance(n.targets[0], ast.Name)]
    grew = True
    while grew:
        grew = False
        for name, value in binds:
            root = _root_and_ascent(value)
            if name in names or counts.get(name) != 1 or root is None or root[0] not in names:
                continue
            if names[root[0]] + root[1] <= _MAX_ASCENT:
                names[name] = names[root[0]] + root[1]
                grew = True
    return names


_LINK_METHODS = frozenset({"symlink_to", "hardlink_to", "link_to"})
_LINK_FUNCTIONS = frozenset({"symlink", "link"})


def _links_out_of_temp(func: ast.FunctionDef | ast.AsyncFunctionDef, temp: dict[str, int]) -> bool:
    """Whether *func* (nested defs included) makes a link whose target is not provably under a temp directory.

    Such a link makes a walk through the temp tree read the target (`link.symlink_to(REPO_ROOT)`), so no
    temp name in *func* is trusted then (fail closed).
    """
    for call in ast.walk(func):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.args):
            continue
        is_method = call.func.attr in _LINK_METHODS
        is_function = call.func.attr in _LINK_FUNCTIONS and isinstance(call.func.value, ast.Name)
        if (is_method or is_function) and not _is_temp_rooted(call.args[0], temp):
            return True
    return False


def temp_dir_glob_patterns(tree: ast.AST) -> set[int]:
    """`id()` of every pattern constant passed to a `.glob`/`.rglob` walked from a temporary directory."""
    patterns: set[int] = set()
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        temp = _temp_dir_names(func)
        if not temp or _links_out_of_temp(func, temp):
            continue
        for call in scope_nodes(func):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.args):
                continue
            if call.func.attr in {"glob", "rglob"} and _is_temp_rooted(call.func.value, temp):
                patterns.add(id(call.args[0]))
    return patterns
