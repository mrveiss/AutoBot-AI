# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No Python source reads a name ``NetworkConstants`` or ``ServiceURLs`` does not define (#24221).

Both classes resolve names when they are read, so neither an import nor a linter notices a wrong one.
"""

import ast
from pathlib import Path

from repo_tests._infra_backend_names import tracked_py
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache

_DEFINING = "autobot_shared/network_constants.py"
#: Class name -> the module-level dict whose keys it resolves on access.
_LAZY_TABLES = {"NetworkConstants": "_LAZY_CONFIG_VALUES", "ServiceURLs": "_LAZY_SERVICE_URLS"}


def _population(root: Path) -> list[str]:
    return tracked_py(root)


REACH = declare(
    "network-constant-reads",
    discover=_population,
    what="tracked python modules swept for an undefined network name",
    floor=10120,
    growth=1500,
)


def _lazy_keys(tree: ast.Module, table: str) -> set[str]:
    for node in tree.body:
        targets = [node.target] if isinstance(node, ast.AnnAssign) else getattr(node, "targets", [])
        if any(getattr(target, "id", "") == table for target in targets):
            return {key.value for key in node.value.keys}
    raise AssertionError(f"{table} not found in {_DEFINING}")


def _class_names(tree: ast.Module, cls: str) -> set[str]:
    """Names with a value or a function in the class body; a bare annotation defines nothing."""
    body = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == cls).body
    names = {node.name for node in body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for node in body:
        if isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            names.add(node.target.id)
    return names


def defined_names() -> dict[str, set[str]]:
    tree = parse_cache.parse((repo_root() / _DEFINING).read_text(encoding="utf-8"))
    return {cls: _class_names(tree, cls) | _lazy_keys(tree, table) for cls, table in _LAZY_TABLES.items()}


def unknown_reads(source: str, defined: dict[str, set[str]]) -> list[str]:
    """``Class.NAME`` reads in *source* whose name the class does not define."""
    found = []
    for node in ast.walk(parse_cache.parse(source)):
        if not isinstance(node, ast.Attribute) or node.attr.startswith("__"):
            continue
        owner = getattr(node.value, "id", None) or getattr(node.value, "attr", None)
        if owner in defined and node.attr not in defined[owner]:
            found.append(f"{owner}.{node.attr} (line {node.lineno})")
    return found


def test_no_source_reads_an_undefined_network_name():
    root, defined, wrong = repo_root(), defined_names(), []
    examined = REACH.examined(root)
    for rel in examined:
        source = (root / rel).read_text(encoding="utf-8", errors="replace")
        if any(cls in source for cls in _LAZY_TABLES):
            wrong.extend(f"{rel}: {read}" for read in unknown_reads(source, defined))
    REACH.completed(examined, root)
    assert not wrong, "names these classes do not define:\n" + "\n".join(wrong)


def test_a_planted_wrong_name_is_reported():
    planted = "a = NetworkConstants.REDIS_HOST\nb = ServiceURLs.AI_STACK\nc = NetworkConstants.REDIS_VM_IP\n"
    assert unknown_reads(planted, defined_names()) == [
        "NetworkConstants.REDIS_HOST (line 1)",
        "ServiceURLs.AI_STACK (line 2)",
    ]
