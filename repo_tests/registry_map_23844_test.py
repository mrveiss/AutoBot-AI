# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every registry is mapped to a connection point or excluded with a reason (#23844)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._registry_map import EXCLUDED, POINTS

from autobot_shared.plugin_sdk.point_catalog import CONTRACTS
from autobot_shared.testfile_names import is_test_filename
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import tracked_paths

_ROOTS = ("autobot-backend", "autobot_shared")
_TEST_FOLDERS = frozenset({"tests", "testkit"})
#: 62 registries when this was written; far fewer means the scan lost a root.
_MIN_REGISTRIES = 40
_STORE_NAME = re.compile(r"(^|_)REGISTRY$|^_registry$")


_CONTAINER_CALLS = frozenset(
    {
        "dict",
        "list",
        "set",
        "defaultdict",
        "OrderedDict",
        "deque",
        "WeakSet",
        "WeakValueDictionary",
        "WeakKeyDictionary",
    }
)
_CONTAINER_NODES = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
_WRITES = frozenset({"append", "add", "update", "setdefault", "insert", "extend", "appendleft"})


def _module_level(body: list[ast.stmt]):
    """The statements a module runs at import, including those inside ``if``, ``try`` and ``with``."""
    for node in body:
        yield node
        if isinstance(node, (ast.If, ast.Try, ast.With)):
            nested = [*node.body, *getattr(node, "orelse", []), *getattr(node, "finalbody", [])]
            nested += [statement for handler in getattr(node, "handlers", []) for statement in handler.body]
            yield from _module_level(nested)


def _is_container(value: ast.expr | None) -> bool:
    if isinstance(value, ast.Call):
        return getattr(value.func, "id", getattr(value.func, "attr", None)) in _CONTAINER_CALLS
    return isinstance(value, _CONTAINER_NODES)


def _containers(tree: ast.Module) -> set[str]:
    names = set()
    for node in _module_level(tree.body):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and _is_container(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def _written_by(function: ast.AST) -> set[str]:
    """The names *function* writes an element into, or rebinds as a global."""
    names = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _WRITES:
            names.add(getattr(node.func.value, "id", None))
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            names.add(getattr(node.value, "id", None))
        elif isinstance(node, ast.Global):
            names.update(node.names)
    return names - {None}


def _stores(tree: ast.Module) -> set[str]:
    """Module-level containers named as a registry, or written by a ``register*`` function of the module."""
    containers = _containers(tree)
    named = {name for name in containers if _STORE_NAME.search(name)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.lstrip("_").startswith("register"):
            named |= containers & _written_by(node)
    return named


def registries(root: Path) -> set[str]:
    """``<path>::<name>`` for every registry in the production Python under the two roots."""
    found = set()
    for name in tracked_paths(root, *_ROOTS):
        rel = Path(name)
        if rel.suffix != ".py" or is_test_filename(rel.name) or _TEST_FOLDERS.intersection(rel.parts):
            continue
        tree = parse((root / rel).read_text(encoding="utf-8"))
        classes = [n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name.endswith("Registry")]
        found.update(f"{rel.as_posix()}::{name}" for name in [*classes, *_stores(tree)])
    return found


def test_every_registry_is_in_the_map_and_the_map_names_no_other() -> None:
    found = registries(repo_root())

    assert len(found) >= _MIN_REGISTRIES, f"found {len(found)} registries, below the floor of {_MIN_REGISTRIES}"
    assert sorted(found - set(POINTS) - set(EXCLUDED)) == [], "add each to repo_tests/_registry_map.py"
    assert sorted((set(POINTS) | set(EXCLUDED)) - found) == [], "delete the entries that are gone"


def test_each_entry_names_a_real_point_or_gives_a_reason() -> None:
    assert not set(POINTS) & set(EXCLUDED)
    assert set(POINTS.values()) <= set(CONTRACTS)
    assert all(reason.strip() for reason in EXCLUDED.values())


@pytest.mark.parametrize(
    "source",
    [
        "_REGISTRY = {}\n",
        "_registry: list = list()\n",
        "_a = {}\ndef register_a(k):\n    _a[k] = 1\n",
        "_a = dict()\ndef register_a(k):\n    _a.setdefault(k, 1)\n",
        "_a = defaultdict(list)\ndef register_a(k):\n    _a[k].append(1)\n    _a.update({k: 1})\n",
        "_a: set[str] = set()\ndef _register_a(k):\n    _a.add(k)\n",
        "_a: list = []\ndef register_a(k):\n    global _a\n    _a = [*_a, k]\n",
        "if X:\n    _a = []\ndef register_a(k):\n    _a.insert(0, k)\n",
        "try:\n    _a = []\nexcept E:\n    _a = []\ndef register_a(k):\n    _a.extend(k)\n",
        "_a = {}\ndef register_a(k):\n    def decorator(f):\n        _a[k] = f\n    return decorator\n",
    ],
)
def test_each_form_of_store_is_found(source: str) -> None:
    assert _stores(parse(source))


def test_a_container_no_register_function_writes_is_not_a_store() -> None:
    assert not _stores(parse("_cache = {}\ndef remember(k):\n    _cache[k] = 1\n"))
