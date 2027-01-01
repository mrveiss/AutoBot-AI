# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Test code walks Ansible tasks with ``testkit.ansible_tasks``, not with a walker of its own (#23024).

The copies had drifted: some did not enter ``rescue``/``always``, so a guard reported "nothing
found" about tasks it never read.

WHAT IS A WALKER
    A function that names ``block`` or ``rescue`` (the text, or a module constant that lists it)
    AND goes down by itself: it calls itself, runs a ``while`` loop, or loops over a collection
    of those keys.

NOT SEEN
    A walker over every mapping and list of a document (it names no task key: a different
    question), a fixed one-level read such as ``task["block"]``, and a walker in a file that
    mentions neither YAML nor Ansible.

Use ``walk_tasks``, ``walk_with_ancestors`` (inherited tags, ``become``, ``no_log``) or
``child_lists`` (a walk with its own state). An entry in ``ALLOWED`` needs a reason and goes
when the function no longer matches.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths_if_any

CANONICAL = "autobot-backend/testkit/ansible_tasks.py"
SCAN_ROOTS = (
    "autobot-backend",
    "autobot-infrastructure",
    "autobot-slm-backend",
    "autobot_shared",
    "pipeline-scripts",
    "repo_tests",
    "tools",
)
HELPER_DIRS = frozenset({"repo_tests", "testkit", "tests"})
ALLOWED = {
    "autobot-backend/tests/migrations/test_ansible_migration_contract.py::_expand_with_includes": (
        "follows includes; the walk into blocks is walk_tasks"
    ),
}
_NEST = frozenset({"block", "rescue"})
_ABOUT_ANSIBLE = re.compile(r"yaml|\.yml|ansible|playbook")
_Function = (ast.FunctionDef, ast.AsyncFunctionDef)


def _names_nest(node: ast.AST, constants: set[str]) -> bool:
    return any(
        (isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in _NEST)
        or (isinstance(n, ast.Name) and n.id in constants)
        for n in ast.walk(node)
    )


def _nest_constants(tree: ast.Module) -> set[str]:
    """``BLOCK_KEYS`` and every module-level tuple, list or set that lists a nesting key."""
    constants = {"BLOCK_KEYS"}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, (ast.Tuple, ast.List, ast.Set)):
            if _names_nest(node.value, constants):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                constants.update(t.id for t in targets if isinstance(t, ast.Name))
    return constants


def _is_key_collection(node: ast.AST, constants: set[str]) -> bool:
    """A constant that lists the keys, or a literal that does; ``[b, *b["block"]]`` is one block's tasks."""
    if isinstance(node, ast.Name):
        return node.id in constants
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return False
    keys = [e.value if isinstance(e, ast.Starred) else e for e in node.elts]
    return any(isinstance(k, (ast.Constant, ast.Name)) and _names_nest(k, constants) for k in keys)


def _goes_down(function: ast.AST, constants: set[str]) -> bool:
    for node in ast.walk(function):
        if isinstance(node, ast.While):
            return True
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == function.name:
            return True
        if isinstance(node, (ast.For, ast.comprehension)) and _is_key_collection(node.iter, constants):
            return True
    return False


def walkers(source: str) -> list[str]:
    """The name of every hand-written task walker in ``source``."""
    if not _ABOUT_ANSIBLE.search(source):
        return []
    tree = parse_cache.parse(source)
    constants = _nest_constants(tree)
    return [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, _Function) and _names_nest(node, constants) and _goes_down(node, constants)
    ]


def _is_test_code(rel: str) -> bool:
    return is_test_filename(rel, include_js=False) or bool(HELPER_DIRS & set(rel.split("/")[:-1]))


def _population(root: Path) -> list[str]:
    tracked = tracked_paths_if_any(root, *SCAN_ROOTS)
    return [rel for rel in tracked if rel.endswith(".py") and rel != CANONICAL and _is_test_code(rel)]


def _all_python(root: Path) -> int:
    """Every tracked ``.py`` under the roots -- the reference population."""
    return sum(1 for rel in tracked_paths_if_any(root, *SCAN_ROOTS) if rel.endswith(".py"))


REACH = declare(
    "ansible-task-walker-scan-23024",
    discover=_population,
    reference=_all_python,
    min_fraction=0.35,
    what="test python source",
    roots=SCAN_ROOTS,
)


@functools.lru_cache(maxsize=1)
def _found() -> frozenset[str]:
    root = repo_root()
    return frozenset(
        f"{rel}::{name}" for rel in REACH.examined(root) for name in walkers((root / rel).read_text(encoding="utf-8"))
    )


def test_no_test_walks_ansible_tasks_by_hand() -> None:
    new = sorted(_found() - ALLOWED.keys())
    assert not new, "use testkit.ansible_tasks instead of a walker of your own:\n  " + "\n  ".join(new)


def test_every_exception_is_still_needed() -> None:
    stale = sorted(ALLOWED.keys() - _found())
    assert not stale, f"these no longer match; remove them from ALLOWED: {stale}"


_RECURSIVE = """
import yaml
def flat(tasks):
    for task in tasks or []:
        yield task
        yield from flat(task.get("block"))
"""
_OVER_KEYS = """
import yaml
_NESTED = ("block", "rescue", "always")
def flat(tasks):
    return tasks + [t for task in tasks for key in _NESTED for t in task.get(key, [])]
"""
_STACK = """
import yaml
def find(tasks):
    pending = list(tasks)
    while pending:
        pending += pending.pop().get("rescue", [])
"""


@pytest.mark.parametrize(
    ("source", "name"), [(_RECURSIVE, "flat"), (_OVER_KEYS, "flat"), (_STACK, "find")], ids=["self", "keys", "stack"]
)
def test_a_planted_walker_is_named(source: str, name: str) -> None:
    assert walkers(source) == [name]


@pytest.mark.parametrize(
    "source",
    [
        'import yaml\ndef one(task):\n    return [t["name"] for t in task["block"]]\n',
        'import yaml\ndef with_block(b):\n    return [t for t in [b, *b["block"]]]\n',
        "import yaml\ndef every(node):\n    for value in node.values():\n        every(value)\n",
        "import yaml\nfrom testkit.ansible_tasks import walk_tasks\ndef all_of(t):\n    return list(walk_tasks(t))\n",
    ],
    ids=["one-block", "block-and-its-tasks", "every-mapping", "the-shared-walker"],
)
def test_what_is_not_a_walker_is_left_alone(source: str) -> None:
    assert walkers(source) == []
