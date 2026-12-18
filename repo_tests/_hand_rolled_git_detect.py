# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Detector for a hand-rolled git process spawn in production code (#16218).

``autobot_shared.git_probe`` (``run_git`` / ``start_git``) is the canonical git call: it scrubs every
``GIT_*`` variable and applies a default timeout. A ``subprocess.run(["git", ...])`` elsewhere gets
neither, and a ``git fetch`` through one inherits ``GIT_CONFIG_*`` (CWE-15) and can hang forever.

A SPAWN is a call to ``subprocess.run/Popen/call/check_call/check_output`` or
``asyncio.create_subprocess_exec/shell`` whose first argument names ``git`` -- a list/tuple
(``["git", ...]``), a bare positional (``"git", "status"``) or a command string (``"git status"``).
The predicates are ``tools.lint._subprocess_ast``'s, shared with the two env-scrub gates.

KNOWN GAPS (stated so a clean result is not read as wider than it is):
* argv built through a variable (``cmd = ["git", ...]; subprocess.run(cmd)``) and an argv head that
  is not a literal (``[GIT, ...]``, ``[*parts]``); a literal head concatenated with more argv
  (``["git"] + rest``) IS seen, one that only ends in ``["git"]`` (``rest + ["git"]``) is not;
* a git invocation inside a ``bash -c`` string;
* ``os.system`` / ``os.popen`` / ``shutil.which("git")``-then-spawn indirections;
* a spawn through a wrapper (``_git(repo, ...)``) is out of reach by construction -- the wrapper's own
  ``subprocess.run`` is what is counted.
"""

from __future__ import annotations

import ast

from tools.lint import _parse_cache as parse_cache
from tools.lint._subprocess_ast import (
    _ASYNC_SUBPROCESS_CALLS,
    _SUBPROCESS_CALLS,
    _command_arguments,
    _is_async_subprocess_call,
    _is_git_argv,
    _is_subprocess_call,
    _names_git,
)

#: The one module allowed to spawn git directly: it IS the canonical call.
CANONICAL_HOME = "autobot_shared/git_probe.py"

_STDLIB_MODULES = frozenset({"subprocess", "asyncio"})
#: Modules a spawn function can be imported from: ``asyncio.subprocess`` re-exports the asyncio starters.
_STARTER_SOURCES = _STDLIB_MODULES | {"asyncio.subprocess"}
_STARTERS = _SUBPROCESS_CALLS | _ASYNC_SUBPROCESS_CALLS


def _bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    """``(module names, bare function names)`` bound to ``subprocess``/``asyncio`` in this file.

    ``import asyncio.subprocess as sp`` and ``from asyncio import subprocess as sp`` bind a module alias too.
    """
    modules, functions = set(_STDLIB_MODULES), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname for a in node.names if a.name in _STARTER_SOURCES and a.asname)
        elif isinstance(node, ast.ImportFrom) and node.module in _STARTER_SOURCES:
            functions.update(a.asname or a.name for a in node.names if a.name in _STARTERS)
            if node.module == "asyncio":
                modules.update(a.asname for a in node.names if a.name == "subprocess" and a.asname)
    return modules, functions


def _is_concatenated_git_argv(node: ast.Call) -> bool:
    """``["git"] + [...]``: the command's first argument is a ``+`` chain whose leftmost operand names git.

    ``_is_git_argv`` reads only a list/tuple/string, so a ``BinOp`` argv was invisible to it (#22435).
    """
    arguments = _command_arguments(node)
    if not arguments or not isinstance(arguments[0], ast.BinOp):
        return False
    head = arguments[0]
    while isinstance(head, ast.BinOp) and isinstance(head.op, ast.Add):
        head = head.left
    if not isinstance(head, (ast.List, ast.Tuple)) or not head.elts:
        return False
    first = head.elts[0]
    return isinstance(first, ast.Constant) and isinstance(first.value, str) and _names_git(first.value)


def _asyncio_roots(tree: ast.Module) -> set[str]:
    """Names bound to the ``asyncio`` package itself: ``asyncio``, plus any ``import asyncio as aio``."""
    roots = {"asyncio"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.asname for a in node.names if a.name == "asyncio" and a.asname)
    return roots


def _is_qualified_async_spawn(node: ast.Call, asyncio_roots: set[str]) -> bool:
    """``asyncio.subprocess.create_subprocess_exec(...)``, ``asyncio`` under any of its bound names (#22435).

    The shared predicate needs a ``Name`` receiver, so the nested ``<asyncio>.subprocess`` one is matched here.
    """
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in _ASYNC_SUBPROCESS_CALLS:
        return False
    owner = func.value
    return (
        isinstance(owner, ast.Attribute)
        and owner.attr == "subprocess"
        and isinstance(owner.value, ast.Name)
        and owner.value.id in asyncio_roots
    )


def count_git_spawns(source: str, *, strict: bool = False) -> int:
    """Number of hand-rolled git process spawns in *source*.

    Source that does not parse counts 0, unless ``strict``: then the parse error propagates so the sweep can
    name the file instead of treating it as clean (#22435).
    """
    try:
        tree = parse_cache.parse(source)
    except (SyntaxError, ValueError):
        if strict:
            raise
        return 0
    modules, functions = _bindings(tree)
    asyncio_roots = _asyncio_roots(tree)
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            _is_subprocess_call(node, modules, functions)
            or _is_async_subprocess_call(node, modules, functions)
            or _is_qualified_async_spawn(node, asyncio_roots)
        )
        and (_is_git_argv(node) or _is_concatenated_git_argv(node))
    )
