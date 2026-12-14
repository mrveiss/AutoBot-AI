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
  is not a literal (``[GIT, ...]``, ``["git"] + rest`` is seen, ``[*parts]`` is not);
* a git invocation inside a ``bash -c`` string;
* ``os.system`` / ``os.popen`` / ``shutil.which("git")``-then-spawn indirections;
* a spawn through a wrapper (``_git(repo, ...)``) is out of reach by construction -- the wrapper's own
  ``subprocess.run`` is what is counted.
"""

from __future__ import annotations

import ast
from pathlib import PurePosixPath

from tools.lint._subprocess_ast import (
    _ASYNC_SUBPROCESS_CALLS,
    _SUBPROCESS_CALLS,
    _is_async_subprocess_call,
    _is_git_argv,
    _is_subprocess_call,
)

#: The one module allowed to spawn git directly: it IS the canonical call.
CANONICAL_HOME = "autobot_shared/git_probe.py"

_SKIP_PARTS = frozenset({"node_modules", ".git", ".worktrees", "__pycache__"})
_STDLIB_MODULES = frozenset({"subprocess", "asyncio"})
_STARTERS = _SUBPROCESS_CALLS | _ASYNC_SUBPROCESS_CALLS


def is_skipped(rel: str) -> bool:
    """True when a repo-RELATIVE path part is a skipped directory."""
    return bool(_SKIP_PARTS & set(PurePosixPath(rel).parts[:-1]))


def _bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    """``(module names, bare function names)`` bound to ``subprocess``/``asyncio`` in this file."""
    modules, functions = set(_STDLIB_MODULES), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname for a in node.names if a.name in _STDLIB_MODULES and a.asname)
        elif isinstance(node, ast.ImportFrom) and node.module in _STDLIB_MODULES:
            functions.update(a.asname or a.name for a in node.names if a.name in _STARTERS)
    return modules, functions


def count_git_spawns(source: str) -> int:
    """Number of hand-rolled git process spawns in *source*; 0 for source that does not parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return 0
    modules, functions = _bindings(tree)
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (_is_subprocess_call(node, modules, functions) or _is_async_subprocess_call(node, modules, functions))
        and _is_git_argv(node)
    )
