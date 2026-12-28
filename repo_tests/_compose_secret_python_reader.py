# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The Python half of the compose ``*_FILE`` reader guard (#19368).

Split out of ``compose_file_secret_has_reader_test.py`` when that file reached the 600-line ceiling (#5060): the
seam is the ``ast`` classification of one name, which needs no glob and no compose data. The guard keeps the
reader globs; this module only says whether a parsed file READS a name, refuses a constant it cannot classify, or
knows the use is not a read. It never guesses.

READS: the key of ``getenv`` / ``environ.get`` / ``read_secret_file`` (positional, or by its keyword: ``key=`` /
``var_name=``), an ``environ[...]`` subscript in a load context, and an INPUT field alias. KNOWN NON-READS: the other
arguments of those calls (defaults), a registry call's arguments, a docstring, an ``environ[...]`` store or delete,
``serialization_alias`` (output only) and an ``alias`` that a ``validation_alias`` overrides. Anything else equal to
the name is a refusal, ``unanalysable: unrecognised use of NAME at path:line``.
"""

from __future__ import annotations

import ast
import re

from tools.lint._parse_cache import parse

#: A registry call (``_register("X_FILE", ...)``) documents a name; it reads nothing.
_REGISTRATION = re.compile(r"^_?register")
#: The parameter that carries the env key, by callee. ``environ.get`` is told from other ``.get`` by its receiver.
_KEY_PARAMS = {"getenv": "key", "environ.get": "key", "read_secret_file": "var_name"}  # pragma: allowlist secret
#: Keyword aliases that only shape OUTPUT: never an input name.
_OUTPUT_ALIASES = ("serialization_alias",)


def _is_environ(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "environ") or (
        isinstance(node, ast.Attribute) and node.attr == "environ"
    )


def _is_name(node: ast.expr | None, name: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == name


def _callee(func: ast.expr) -> str:
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _key_param(func: ast.expr) -> str | None:
    """The name of the key parameter when *func* reads an env variable, else ``None``."""
    called = _callee(func)
    if called == "get" and isinstance(func, ast.Attribute) and _is_environ(func.value):
        return _KEY_PARAMS["environ.get"]
    return _KEY_PARAMS.get(called) if called != "get" else None


def _key_node(node: ast.Call, param: str) -> ast.expr | None:
    """The argument bound to the key parameter: the first positional, else the keyword of that name."""
    if node.args:
        return node.args[0]
    return next((kw.value for kw in node.keywords if kw.arg == param), None)


def _is_input_alias(kw: ast.keyword, keywords: list[ast.keyword]) -> bool:
    """An alias keyword that names an input: ``validation_alias`` wins over ``alias`` when both are given."""
    if not kw.arg or not kw.arg.endswith("alias") or kw.arg in _OUTPUT_ALIASES:
        return False
    return kw.arg != "alias" or not any(other.arg == "validation_alias" for other in keywords)


def _mark_arguments(node: ast.Call, key: ast.expr | None, name: str, read: set[int], ignored: set[int]) -> None:
    """Sort a call's other arguments: an input alias is a read; any other alias keyword, and every argument of a
    reading or registry call that is not the key, is a known non-read."""
    quiet = key is not None or _REGISTRATION.match(_callee(node.func)) is not None
    for arg in node.args:
        if quiet and arg is not key:
            ignored.add(id(arg))
    for kw in node.keywords:
        if kw.value is key:
            continue
        if _is_input_alias(kw, node.keywords) and _is_name(kw.value, name):
            read.add(id(kw.value))
        elif quiet or (kw.arg and kw.arg.endswith("alias")):
            ignored.add(id(kw.value))


def _call_marks(node: ast.Call, name: str, read: set[int], ignored: set[int]) -> None:
    """Sort a call's constants into reads and known non-reads (see the module docstring)."""
    param = _key_param(node.func)
    key = _key_node(node, param) if param else None
    if key is not None:
        (read if _is_name(key, name) else ignored).add(id(key))
    _mark_arguments(node, key, name, read, ignored)


def _subscript_mark(node: ast.Subscript, name: str, read: set[int], ignored: set[int]) -> None:
    """``environ[NAME]`` read in a load context; a store or delete reads nothing."""
    if _is_environ(node.value) and _is_name(node.slice, name):
        (read if isinstance(node.ctx, ast.Load) else ignored).add(id(node.slice))


def _recognised(tree: ast.AST, name: str) -> tuple[set[int], set[int]]:
    """``(ids of constants that read *name*, ids that are docstrings or documentation)`` in *tree*."""
    read: set[int] = set()
    ignored: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            _call_marks(node, name, read, ignored)
        elif isinstance(node, ast.Subscript):
            _subscript_mark(node, name, read, ignored)
        elif isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr):
                ignored.add(id(first.value))
    return read, ignored


def python_reads(name: str, path: str, text: str) -> tuple[bool, str]:
    """``(reads, refusal)``: a constant equal to *name* that is neither a read nor documentation is a refusal.

    Raises ``SyntaxError`` for text that does not parse; the caller names that refusal.
    """
    tree = parse(text)
    read, ignored = _recognised(tree, name)
    stray = [n.lineno for n in ast.walk(tree) if _is_name(n, name) and id(n) not in read | ignored]
    if stray:
        return False, f"unanalysable: unrecognised use of {name} at {path}:{min(stray)}"
    return bool(read), ""
