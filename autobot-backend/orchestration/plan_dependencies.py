# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a model's plan says must run before what (#17979).

The model names its own task ids; the plan's tasks get generated ones. A
reference is read only where it can mean one task: by the id the model gave, by
an agent or action that one task alone has, or, when it gave no ids at all, by
a position whose counting base the other references settle. Anything else is
kept on the plan as not understood, which is not the same as no dependencies.
"""

import re
from typing import Any, Dict, List, Set, Tuple

# Key of ``plan.metadata``: references that could not be read. Absent when all were.
UNREADABLE_DEPENDENCIES = "unreadable_dependencies"
# Key of ``plan.metadata``: the same references, one for one, as codes and task ids (#24553).
UNREADABLE_DETAILS = "unreadable_dependency_details"

_POSITION = re.compile(r"(?:(?:task|step|t)[ _#-]?|#)?(\d{1,4})", re.IGNORECASE)


def _key(value: Any) -> str:
    """*value* as a reference or an id; empty when it is neither text nor a whole number."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()


def _listed(value: Any) -> List[Any]:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def _index(specs: List[Dict[str, Any]], *fields: str) -> Dict[str, Set[int]]:
    """Which tasks carry each value of *fields*."""
    found: Dict[str, Set[int]] = {}
    for i, spec in enumerate(specs):
        for field in fields:
            if key := _key(spec.get(field)):
                found.setdefault(key, set()).add(i)
    return found


def _position_base(references: List[Tuple[int, str]], count: int) -> int | None:
    """0 or 1 when only that way of counting reads every positional reference, else None."""
    numbered = [(i, int(m.group(1))) for i, ref in references if (m := _POSITION.fullmatch(ref))]
    bases = [b for b in (0, 1) if all(0 <= n - b < count and n - b != i for i, n in numbered)]
    return bases[0] if numbered and len(bases) == 1 else None


def _resolve(ref: str, ids: Dict[str, Set[int]], names: Dict[str, Set[int]], base: int | None) -> int | None:
    """The one task *ref* can mean, or None."""
    found = ids.get(ref) or names.get(ref)
    if found:
        return next(iter(found)) if len(found) == 1 else None
    match = _POSITION.fullmatch(ref)
    return int(match.group(1)) - base if match and base is not None else None


def _waits_for(graph: Dict[str, List[str]], task: str, other: str) -> bool:
    """Whether *task* is *other*, or waits for it through any chain."""
    seen, pending = set(), [task]
    while pending:
        current = pending.pop()
        if current == other:
            return True
        if current not in seen:
            seen.add(current)
            pending.extend(graph[current])
    return False


def _without_cycles(graph: Dict[str, List[str]]) -> Tuple[Dict[str, List[str]], List[str]]:
    """*graph* without the edges that lie on a cycle, and the tasks those edges belonged to."""
    on_cycle = {(task, dep) for task, deps in graph.items() for dep in deps if _waits_for(graph, dep, task)}
    kept = {task: [dep for dep in deps if (task, dep) not in on_cycle] for task, deps in graph.items()}
    return kept, [task for task in graph if any(task == edge[0] for edge in on_cycle)]


def _unread(task_id: str, ref: str) -> Dict[str, Any]:
    """An unread reference as code and values; a positional one is left out, as it would read as a step number."""
    return {
        "code": "unreadable_reference",
        "task_id": task_id,
        "reference": "" if _POSITION.fullmatch(ref) else ref[:40],
    }


def map_plan_dependencies(
    specs: List[Dict[str, Any]], task_ids: List[str]
) -> Tuple[Dict[str, List[str]], List[str], List[Dict[str, Any]]]:
    """The dependency graph in generated *task_ids*, and what of the model's could not be read.

    The graph holds only references that resolve; the edges of a cycle are left out.
    What could not be read comes twice, one for one: as log text and as codes (#24553).
    """
    ids, names = _index(specs, "id"), _index(specs, "agent", "action")
    references = [(i, _key(ref)) for i, spec in enumerate(specs) for ref in _listed(spec.get("dependencies"))]
    base = None if ids else _position_base([r for r in references if r[1] not in names], len(specs))
    graph: Dict[str, List[str]] = {task_id: [] for task_id in task_ids}
    unreadable: List[str] = []
    coded: List[Dict[str, Any]] = []
    for i, ref in references:
        target = _resolve(ref, ids, names, base) if ref else None
        if target is None or target == i or not 0 <= target < len(task_ids):
            unreadable.append(f"task {i + 1}: {ref[:40]!r}")
            coded.append(_unread(task_ids[i], ref))
        elif task_ids[target] not in graph[task_ids[i]]:
            graph[task_ids[i]].append(task_ids[target])
    graph, cyclic = _without_cycles(graph)
    if cyclic:
        numbers = ", ".join(str(task_ids.index(task) + 1) for task in cyclic)
        unreadable.append(f"tasks {numbers} wait for each other in a cycle")
        coded.append({"code": "cycle", "task_ids": cyclic})
    return graph, unreadable, coded


def in_listed_dependency_order(tasks: List[Any]) -> List[Any]:
    """*tasks* as listed, except that each comes after the tasks it depends on."""
    known = {task.task_id for task in tasks}
    waiting, ordered, placed = list(tasks), [], set()
    while waiting:
        ready = (t for t in waiting if all(d in placed or d not in known for d in t.dependencies or []))
        task = next(ready, waiting[0])
        waiting.remove(task)
        ordered.append(task)
        placed.add(task.task_id)
    return ordered


def carried_dependencies(tasks: List[Any], kept: Set[str]) -> Dict[str, List[str]]:
    """What each task of *tasks* waits for once only the *kept* ones run.

    A dependency on a task that will not run passes to that task's own
    dependencies, as far down as it takes. One that names no task stays as it is.
    """
    own = {task.task_id: list(task.dependencies or []) for task in tasks}

    def through(task_id: str, seen: Set[str]) -> List[str]:
        found: List[str] = []
        for dep in own[task_id]:
            if dep in kept or dep not in own:
                found.append(dep)
            elif dep not in seen:
                seen.add(dep)
                found.extend(through(dep, seen))
        return list(dict.fromkeys(found))

    return {task_id: through(task_id, {task_id}) for task_id in own}
