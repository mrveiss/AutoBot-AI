# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Detectors for the one import route to ``autobot_shared`` (#23161).

A module in ``autobot_shared/`` that is also importable under its bare name runs twice: two singletons, two
circuit breakers, two retry counters. Two things open the second route, and each has a detector here:

* :func:`bare_imports` -- source that names a shared module without the ``autobot_shared.`` prefix;
* :func:`path_entries` / :func:`python_path_entries` -- a unit, task, script or test setup that puts the
  ``autobot_shared`` directory itself on the path. Only its parent may be there.

A bare name that resolves to the importer's own module (the backend's ``models`` or ``security``) is a different
module, not this defect (#23094 covers shared names); :func:`is_own_module` decides that from tracked files. A
re-export shim is not "own": it is the shared module under its bare name.

Not seen, stated rather than discovered later: a module name or path built at run time or joined with ``+``, a
module name held in a list or table and imported from there (``startup_validator`` had one), a YAML list that holds
the path one item per line, Celery or log-config dotted strings, and ``.md`` files (a unit copied from a guide).
"""

from __future__ import annotations

import ast
import functools
import posixpath
import re
from typing import Callable, Iterable, Iterator

from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import strip_trailing_comment

_SHARED_PACKAGE = "autobot_shared"
#: Trees that run as their own service: a bare name there resolves against that tree only.
SERVICE_TREES = frozenset({"autobot-backend", "autobot-slm-backend"})

_IMPORT_CALLS = frozenset({"import_module", "__import__", "importorskip", "find_spec"})
_PATCH_CALLS = frozenset({"patch", "setattr", "delattr"})
_PATH_METHODS = frozenset({"insert", "append", "extend"})
_PATH_CALLS = frozenset({"addsitedir", "syspath_prepend"})
_PATH_WRAPPERS = frozenset({"str", "fspath", "Path"})

_DIR_VARIABLE = re.compile(r"""^\s*([A-Za-z_]\w*_(?:dir|path|root)):\s*["']?[^#\n]*/autobot_shared/?["']?\s*$""")
_PATH_SETTING = re.compile(r"""(?i)(?:\bENV\s+PYTHONPATH\s+|\w*python_?path\w*["']?\s*[=:])(?P<value>.*)$""")
_ROUTE_JINJA = re.compile(r"\{\{(.*?)\}\}")
#: Every file kind the guard reads for a path setting comments with ``#``.
_HASH_MARKER = ("#",)
_TOKEN_SPLIT = re.compile(r"""[:\s"',;=\[\]]+""")


def shared_top_level_names(tracked: Iterable[str]) -> frozenset[str]:
    """Top-level module and package names inside ``autobot_shared/``."""
    names = set()
    for rel in tracked:
        parts = rel.split("/")
        if parts[0] == _SHARED_PACKAGE and len(parts) > 1 and rel.endswith(".py"):
            names.add(parts[1].removesuffix(".py"))
    return frozenset(names - {"__init__"})


def _is_shim(source: str) -> bool:
    """True when *source* only re-exports from ``autobot_shared``."""
    reexports = False
    for node in parse_cache.parse(source).body:
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(f"{_SHARED_PACKAGE}."):
            reexports = True
        elif isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        elif isinstance(node, ast.Assign) and all(getattr(t, "id", "") == "__all__" for t in node.targets):
            continue
        elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            return False
    return reexports


@functools.lru_cache(maxsize=None)
def _tracked_under(python_files: frozenset[str], base: str) -> tuple[str, ...]:
    """The tracked files of the module or package at *base*."""
    return tuple(f for f in python_files if f == f"{base}.py" or f.startswith(f"{base}/"))


def is_own_module(rel: str, name: str, python_files: frozenset[str], read: Callable[[str], str]) -> bool:
    """Whether bare *name*, imported from *rel*, is a real module of the importer's and not the shared one."""
    tree = rel.split("/")[0] if "/" in rel else ""
    roots = [] if tree in ("", _SHARED_PACKAGE) else [tree, posixpath.dirname(rel)]
    if tree not in SERVICE_TREES:
        roots.append("autobot-backend")
    for root in dict.fromkeys(roots):
        files = _tracked_under(python_files, f"{root}/{name}")
        if files:
            return not all(_is_shim(read(f)) for f in files)
    return False


def _route_callee(node: ast.Call) -> str:
    return getattr(node.func, "attr", getattr(node.func, "id", ""))


def _modules_named_by(node: ast.AST) -> Iterator[str]:
    """Every absolute module name *node* imports or patches by literal."""
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        yield node.module
    elif isinstance(node, ast.Call) and node.args:
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            if _route_callee(node) in _IMPORT_CALLS or (_route_callee(node) in _PATCH_CALLS and "." in first.value):
                yield first.value


def bare_imports(tree: ast.AST, names: frozenset[str]) -> list[tuple[int, str]]:
    """``(line, top name)`` for every import of a shared name without the package prefix."""
    found = []
    for node in ast.walk(tree):
        for module in _modules_named_by(node):
            top = module.split(".")[0]
            if top in names:
                found.append((node.lineno, top))
    return found


def _holds_package_dir(text: str) -> bool:
    """Whether any ``:``-separated entry of *text* is the ``autobot_shared`` directory."""
    return any(part.rstrip("/").rsplit("/", 1)[-1] == _SHARED_PACKAGE for part in text.split(":"))


def _rendered(part: ast.AST, is_package_dir: Callable[[ast.AST], bool]) -> str:
    """One part of an f-string as text: the directory, the path separator, or opaque text."""
    if isinstance(part, ast.Constant):
        return str(part.value)
    if isinstance(part.value, ast.Attribute) and part.value.attr == "pathsep":
        return ":"
    return _SHARED_PACKAGE if is_package_dir(part.value) else "\0"


def _is_package_dir(expr: ast.AST, assigned: dict[str, list[ast.AST]], seen: frozenset[str]) -> bool:
    """Whether *expr* evaluates to the ``autobot_shared`` directory (``.parent`` of it does not)."""

    def again(inner: ast.AST) -> bool:
        return _is_package_dir(inner, assigned, seen)

    if isinstance(expr, ast.Constant):
        return isinstance(expr.value, str) and _holds_package_dir(expr.value)
    if isinstance(expr, ast.BinOp):
        return isinstance(expr.op, ast.Div) and again(expr.right)
    if isinstance(expr, ast.JoinedStr):
        return _holds_package_dir("".join(_rendered(part, again) for part in expr.values))
    if isinstance(expr, (ast.Tuple, ast.List)):
        return any(again(item) for item in expr.elts)
    if isinstance(expr, ast.Name) and expr.id not in seen:
        return any(_is_package_dir(v, assigned, seen | {expr.id}) for v in assigned.get(expr.id, []))
    if isinstance(expr, ast.Call):
        if _route_callee(expr) in ("join", "joinpath") and expr.args:
            return again(expr.args[-1])
        if _route_callee(expr) in _PATH_WRAPPERS and expr.args:
            return again(expr.args[0])
        return isinstance(expr.func, ast.Attribute) and again(expr.func.value)
    return False


def _route_bindings(tree: ast.AST) -> dict[str, list[ast.AST]]:
    """Name -> every expression bound to it, ``for`` targets included."""
    assigned: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            pairs = [(t, node.value) for t in node.targets]
        elif isinstance(node, ast.For):
            pairs = [(node.target, node.iter)]
        else:
            continue
        for target, value in pairs:
            if isinstance(target, ast.Name):
                assigned.setdefault(target.id, []).append(value)
    return assigned


def _is_sys_path(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "path" and getattr(node.value, "id", "") == "sys"


def _path_values(node: ast.AST) -> list[ast.AST]:
    """The expressions *node* adds to ``sys.path`` or to a ``PYTHONPATH`` mapping."""
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in _PATH_METHODS and _is_sys_path(func.value):
            return node.args[-1:]
        return node.args[:1] if _route_callee(node) in _PATH_CALLS else []
    if isinstance(node, ast.AugAssign) and _is_sys_path(node.target):
        return [node.value]
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and _is_sys_path(target.value):
                return [node.value]
            if isinstance(target, ast.Subscript) and getattr(target.slice, "value", "") == "PYTHONPATH":
                return [node.value]
    if isinstance(node, ast.Dict):
        return [v for k, v in zip(node.keys, node.values) if getattr(k, "value", "") == "PYTHONPATH"]
    return []


def python_path_entries(tree: ast.AST) -> list[int]:
    """Lines where Python source puts the ``autobot_shared`` directory on the path."""
    assigned = _route_bindings(tree)
    return [
        node.lineno
        for node in ast.walk(tree)
        if any(_is_package_dir(value, assigned, frozenset()) for value in _path_values(node))
    ]


def directory_variables(text: str) -> frozenset[str]:
    """Ansible variables whose value is the ``autobot_shared`` directory."""
    matches = (_DIR_VARIABLE.match(strip_trailing_comment(line, _HASH_MARKER)) for line in text.splitlines())
    return frozenset(match.group(1) for match in matches if match)


def _setting_value(lines: list[str], index: int, value: str) -> str:
    """*value*, plus the indented lines below when the setting continues onto them."""
    if value.strip() not in ("", "[", ">", ">-", "|", "|-"):
        return value
    indent = len(lines[index]) - len(lines[index].lstrip())
    parts = [value]
    for line in lines[index + 1 :]:
        if not line.strip() or len(line) - len(line.lstrip()) <= indent:
            break
        parts.append(strip_trailing_comment(line, _HASH_MARKER))
    return " ".join(parts)


def path_entries(text: str, variables: frozenset[str]) -> list[int]:
    """Lines of a config or shell file whose Python path holds the ``autobot_shared`` directory."""

    def expand(match: re.Match[str]) -> str:
        head, *filters = (part.strip() for part in match.group(1).split("|"))
        is_dir = head in variables and not any(f.startswith("dirname") for f in filters)
        return _SHARED_PACKAGE if is_dir else "J"

    lines = text.splitlines()
    found = []
    for index, raw in enumerate(lines):
        match = _PATH_SETTING.search(strip_trailing_comment(raw, _HASH_MARKER))
        if not match:
            continue
        value = _ROUTE_JINJA.sub(expand, _setting_value(lines, index, match.group("value")))
        if any(token.rstrip("/").rsplit("/", 1)[-1] == _SHARED_PACKAGE for token in _TOKEN_SPLIT.split(value)):
            found.append(index + 1)
    return found
