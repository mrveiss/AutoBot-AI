# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The canonical Ansible task walker for guard tests (#20505).

Guards over the SLM playbooks and roles each re-wrote the same three things: which keys make a
task an include, how to read both include forms (``include_tasks: f.yml`` and
``include_tasks: {file: f.yml}``), and how to walk ``block``/``rescue``/``always``. Two copies of
the include helpers landed in ``test_service_units_self_sufficient_14693.py`` and
``test_update_path_delivery_14809.py``; this module is the one home for them.

Placed beside the other test doubles because ``testkit`` resolves to this package for both
backends (the SLM backend's own ``testkit/`` has no ``__init__``, so it is only reachable by path).

``repo_tests/ansible_task_walker_one_home_23024_test.py`` fails on a new hand-written walker.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

INCLUDE_KEYS = (
    "ansible.builtin.include_tasks",
    "include_tasks",
    "ansible.builtin.import_tasks",
    "import_tasks",
)
BLOCK_KEYS = ("block", "rescue", "always")
#: The task lists of a play, in the order Ansible runs them.
SECTION_KEYS = ("pre_tasks", "tasks", "post_tasks")


def included_file(task: dict) -> str | None:
    """The task file this task includes, or None if it is not an include.

    Ansible accepts both the bare-string form and the mapping form (``{file: f.yml}``). A guard
    that reads only the first treats the second as an ordinary task. Any other shape raises:
    read as "not an include", it would hide the file it names from every guard (#23024).
    """
    for key in INCLUDE_KEYS:
        value = task.get(key)
        if not value:
            continue
        target = value.get("file") if isinstance(value, dict) else value
        if not isinstance(target, str):
            raise ValueError(f"{key} names no task file: {value!r}")
        return target
    return None


def child_lists(mapping: dict, *, handlers: bool = False, rescue: bool = True) -> Iterator:
    """The task lists nested directly in a play or block, for a walk that keeps its own state.

    ``handlers`` also gives a play's handlers; ``rescue=False`` leaves out the tasks that run only
    when a block failed, so that one of them cannot satisfy a guard that asks for a step.
    """
    for key in (*SECTION_KEYS, *(("handlers",) if handlers else ()), *BLOCK_KEYS):
        if (rescue or key != "rescue") and mapping.get(key):
            yield mapping[key]


def walk_with_ancestors(
    container, *, handlers: bool = False, rescue: bool = True, above: tuple[dict, ...] = ()
) -> Iterator[tuple[dict, tuple[dict, ...]]]:
    """Yield ``(mapping, ancestors)``, outermost ancestor first, for what a task inherits."""
    if isinstance(container, list):
        for item in container:
            yield from walk_with_ancestors(item, handlers=handlers, rescue=rescue, above=above)
        return
    if not isinstance(container, dict):
        return
    yield container, above
    for child in child_lists(container, handlers=handlers, rescue=rescue):
        yield from walk_with_ancestors(child, handlers=handlers, rescue=rescue, above=(*above, container))


def walk_tasks(container, *, handlers: bool = False, rescue: bool = True) -> Iterator[dict]:
    """Yield every task mapping in a play, block or list, including nested ones.

    Descends ``pre_tasks``, ``tasks``, ``post_tasks`` and ``block``/``rescue``/``always``; a
    guard reading only ``tasks`` reports "not found" when an include is merely moved.
    """
    for task, _above in walk_with_ancestors(container, handlers=handlers, rescue=rescue):
        yield task


def leaf_tasks(container, inherited: bool = False) -> Iterator[tuple[str, bool]]:
    """Yield ``(name, escalated)`` for every leaf task, honouring ``become`` inheritance.

    ``become`` on a block applies to every task inside it. Only leaves are yielded: a block is
    not a thing that runs.
    """
    if isinstance(container, list):
        for item in container:
            yield from leaf_tasks(item, inherited)
        return
    if not isinstance(container, dict):
        return
    escalated = inherited or container.get("become") is True
    children = [container[key] for key in BLOCK_KEYS if container.get(key)]
    if not children:
        yield container.get("name", "<unnamed>"), escalated
        return
    for child in children:
        yield from leaf_tasks(child, escalated)


def _load_tasks(path: Path) -> list:
    import yaml

    assert path.is_file(), f"file under test is missing: {path}"
    return yaml.safe_load(path.read_text(encoding="utf-8")) or []


def _followable_child(task: dict, parent: Path, root: Path) -> Path | None:
    """The included file when it is a literal path to an existing file inside ``root``."""
    target = included_file(task)
    if not isinstance(target, str) or "{{" in target:
        return None
    child = (parent.parent / target).resolve()
    return child if child.is_file() and root in child.parents else None


def role_tasks(path: Path, root: Path, seen: set | None = None) -> list[dict]:
    """Every task in ``path``, following includes that resolve inside ``root``.

    Includes pointing outside ``root`` (shared tasks) are not this role's tasks and are skipped,
    as are templated (``{{``) targets; an include cycle is cut by ``seen``.
    """
    seen = set() if seen is None else seen
    path, root = path.resolve(), root.resolve()
    if path in seen:
        return []
    seen.add(path)
    out: list[dict] = []
    for task in walk_tasks(_load_tasks(path)):
        out.append(task)
        child = _followable_child(task, path, root)
        if child is not None:
            out.extend(role_tasks(child, root, seen))
    return out


def templated_includes(tasks: list[dict]) -> list[str]:
    """Include targets containing ``{{``, which ``role_tasks`` cannot follow."""
    targets = (included_file(t) for t in tasks)
    return [t for t in targets if isinstance(t, str) and "{{" in t]
