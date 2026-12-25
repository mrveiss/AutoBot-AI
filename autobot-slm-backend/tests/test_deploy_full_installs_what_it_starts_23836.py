# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``deploy-full.yml`` starts only units that an earlier phase of it installs (#23836).

It started the desktop, the NPU and TTS workers and a frontend unit that nothing in it installed, so
its startup phase stopped on every node of those kinds.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

import pytest

yaml = pytest.importorskip("yaml")

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_PLAYBOOKS = _ANSIBLE / "playbooks"
_ROLES = _ANSIBLE / "roles"
_INCLUDES = ("include_tasks", "import_tasks")
_ROLE_INCLUDES = ("include_role", "import_role")

Task = dict[str, Any]


def _load(path: Path) -> list[Task]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or []


def _module(task: Task, *names: str) -> Any:
    """The arguments of the first of the builtin modules ``names`` that ``task`` calls, else None."""
    return next((task[key] for name in names for key in (name, f"ansible.builtin.{name}") if key in task), None)


def _flat(tasks: list[Task]) -> Iterator[Task]:
    """Tasks with those inside ``block``, ``rescue`` and ``always``."""
    for task in tasks:
        yield task
        for part in ("block", "rescue", "always"):
            yield from _flat(task.get(part) or [])


def _expand(tasks: list[Task], here: Path) -> Iterator[Task]:
    """Tasks with those of every role and task file they include."""
    for task in _flat(tasks):
        yield task
        role = _module(task, *_ROLE_INCLUDES)
        if role:
            yield from _role(role["name"], role.get("tasks_from", "main"))
        included = _module(task, *_INCLUDES)
        name = included.get("file") if isinstance(included, dict) else included
        if name and "{{" not in name:
            # A role's file is found from the including file or from the role's tasks directory.
            path = next((p for p in (here / name, here / "tasks" / name) if p.is_file()), None)
            if path is not None:
                yield from _expand(_load(path), here)


def _role(name: str, tasks_from: str = "main") -> Iterator[Task]:
    tasks = _ROLES / name / "tasks"
    yield from _expand(_load(tasks / f"{tasks_from.removesuffix('.yml')}.yml"), tasks)


def _places(play: dict[str, Any], task: Task) -> frozenset[str]:
    """The nodes ``task`` runs on: the group its condition names, else its condition, else the play's groups."""
    when = str(task.get("when", ""))
    if group := re.fullmatch(r"inventory_hostname in groups\['(\w+)'\]", when):
        return frozenset({group.group(1)})
    return frozenset({when}) if when and play["hosts"] == "all" else frozenset(play["hosts"].split(":"))


def _play_tasks(play: dict[str, Any]) -> Iterator[tuple[frozenset[str], Task]]:
    """Every task ``play`` runs, with its nodes. A condition inside a role is not read."""
    if "import_playbook" in play:
        for inner in _load(_PLAYBOOKS / play["import_playbook"]):
            yield from _play_tasks(inner)
        return
    for role in play.get("roles") or []:
        name = role["role"] if isinstance(role, dict) else role
        yield from ((_places(play, {}), task) for task in _role(name))
    for top in _own_tasks(play):
        yield from ((_places(play, top), task) for task in _expand([top], _PLAYBOOKS))


def _own_tasks(play: dict[str, Any]) -> list[Task]:
    return [task for part in ("pre_tasks", "tasks", "post_tasks") for task in play.get(part) or []]


def _items(task: Task) -> list[str]:
    loop = task.get("loop")
    return [item for item in loop if isinstance(item, str)] if isinstance(loop, list) else []


def _installs(task: Task) -> set[str]:
    """Units ``task`` writes, and the packages it installs, which bring a unit of their name."""
    written = _module(task, "template", "copy")
    if isinstance(written, dict):
        dest = str(written.get("dest", ""))
        dests = [dest.replace("{{ item }}", item) for item in _items(task)] or [dest]
        return {m.group(1) for d in dests if (m := re.search(r"/([\w@-]+)\.service$", d))}
    package = _module(task, "apt", "package")
    if isinstance(package, dict) and package.get("state", "present") != "absent":
        names = package.get("name") or []
        return {str(n) for n in ([names] if isinstance(names, str) else names)}
    return set()


def _starts(task: Task) -> set[str]:
    unit = _module(task, "systemd", "systemd_service", "service")
    if not isinstance(unit, dict) or unit.get("state") not in ("started", "restarted"):
        return set()
    if "{{" not in unit["name"]:
        return {unit["name"]}
    units = _items(task)
    assert unit["name"] == "{{ item }}" and units, f"cannot tell which units this starts: {task.get('name')}"
    return set(units)


def _uninstalled(plays: list[dict[str, Any]]) -> set[str]:
    """Units a play of ``plays`` itself starts on nodes where no play up to it installs them."""
    installed: dict[str, set[str]] = {}
    missing: set[str] = set()
    for play in plays:
        for places, task in _play_tasks(play):
            for unit in _installs(task):
                installed.setdefault(unit, set()).update(places)
        for task in _flat(_own_tasks(play)):
            missing |= {unit for unit in _starts(task) if not _places(play, task) <= installed.get(unit, set())}
    return missing


def _full() -> list[dict[str, Any]]:
    return _load(_PLAYBOOKS / "deploy-full.yml")


def test_every_unit_the_full_deployment_starts_is_installed_by_it() -> None:
    started = {unit for play in _full() for task in _flat(_own_tasks(play)) for unit in _starts(task)}
    assert {"redis-stack-server", "autobot-backend", "autobot-npu-worker", "nginx"} <= started, "the scan is blind"
    assert _uninstalled(_full()) == set()


@pytest.mark.parametrize(
    ("role", "unit"),
    [("npu-worker", "autobot-npu-worker"), ("tts-worker", "autobot-tts-worker"), ("nginx", "nginx")],
)
def test_a_role_that_is_no_longer_applied_is_seen(role: str, unit: str) -> None:
    """Control: without the role, its unit is reported."""
    plays = _full()
    for play in plays:
        play["roles"] = [r for r in play.get("roles") or [] if r["role"] != role]
        kept = [t for t in play.get("tasks") or [] if (_module(t, *_ROLE_INCLUDES) or {}).get("name") != role]
        play["tasks"] = kept
    assert _uninstalled(plays) == {unit}


def test_a_unit_only_a_template_defines_is_not_installed() -> None:
    """The frontend role still has the template of its old unit, and no task that writes it."""
    start = {"systemd": {"name": "{{ item }}", "state": "started"}, "loop": ["nginx", "autobot-frontend"]}
    assert (_ROLES / "frontend/templates/autobot-frontend.service.j2").is_file()
    assert _uninstalled([*_full(), {"hosts": "frontend", "tasks": [start]}]) == {"autobot-frontend"}


def test_a_unit_installed_on_other_nodes_is_not_installed() -> None:
    """Both workers were started on the whole ``npu`` group, whichever of them a node had."""
    start = {
        "systemd": {"name": "autobot-tts-worker", "state": "started"},
        "when": "inventory_hostname in groups['npu']",
    }
    assert _uninstalled([*_full(), {"hosts": "all", "tasks": [start]}]) == {"autobot-tts-worker"}


@pytest.mark.parametrize(("role", "needs"), [("frontend", {"nodejs", "nginx"}), ("browser", {"nodejs"})])
def test_what_a_role_needs_is_applied_before_it(role: str, needs: set[str]) -> None:
    """``ROLE_DEPENDENCIES`` in ``services/role_registry.py`` names the same roles for provisioning."""
    (applied,) = [names for p in _full() if role in (names := [r["role"] for r in p.get("roles") or []])]
    assert needs <= set(applied[: applied.index(role)])
