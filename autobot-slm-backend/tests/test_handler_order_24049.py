# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""systemd reads a changed unit file before a handler restarts the unit (#24049).

Ansible runs notified handlers in the order of ``handlers/main.yml``, not in the order of ``notify``. A restart that
stands before the reload starts the service with the old unit, and the change waits for the next restart.

In a play with several roles only the last handler named ``reload systemd`` counts, and it may stand after another
role's restart. So the shared restart also reloads by itself; the order within a role keeps the handler files honest.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

_ROLES = Path(__file__).resolve().parents[1] / "ansible" / "roles"
_BLOCKS = ("block", "rescue", "always")
_SERVICE = (
    "ansible.builtin.systemd",
    "systemd",
    "ansible.builtin.service",
    "service",
    "ansible.builtin.systemd_service",
)
_INCLUDE = ("ansible.builtin.include_tasks", "include_tasks")


def _tasks(text: str) -> Iterator[dict[str, Any]]:
    """Every task of a task or handler file, those inside blocks included."""
    pending = list(yaml.safe_load(text) or [])
    while pending:
        task = pending.pop(0)
        yield task
        for key in _BLOCKS:
            pending.extend(task.get(key) or [])


def _is_reload(handler: dict[str, Any]) -> bool:
    return any(isinstance(handler.get(key), dict) and handler[key].get("daemon_reload") for key in _SERVICE)


def _is_restart(handler: dict[str, Any]) -> bool:
    if any(isinstance(handler.get(key), dict) and handler[key].get("state") == "restarted" for key in _SERVICE):
        return True
    return any("restart_unit.yml" in str(handler.get(key, "")) for key in _INCLUDE)


def _reloads_itself(handler: dict[str, Any]) -> bool:
    said = (handler.get("vars") or {}).get("restart_unit_daemon_reload", False)
    return _is_reload(handler) or str(said).lower() in ("true", "yes", "on", "1")  # a quoted "false" is a no


def _names(value: Any) -> set[str]:
    return {value} if isinstance(value, str) else set(value or [])


def _too_early(handlers: str, tasks: str) -> list[tuple[str, str]]:
    """``(task, handler)`` for each restart that runs before the reload the same task notifies."""
    order = list(_tasks(handlers))
    found = []
    for task in _tasks(tasks):
        notified = _names(task.get("notify"))
        reached = [
            i for i, handler in enumerate(order) if notified & ({handler["name"]} | _names(handler.get("listen")))
        ]
        reloads = [i for i in reached if _is_reload(order[i])]
        for i in reached:
            if reloads and i < min(reloads) and _is_restart(order[i]) and not _reloads_itself(order[i]):
                found.append((str(task.get("name")), order[i]["name"]))
    return found


def test_the_shared_restart_reads_the_unit_files_itself() -> None:
    text = (_ROLES.parent / "_shared" / "tasks" / "restart_unit.yml").read_text(encoding="utf-8")
    reloads = [task["ansible.builtin.systemd"]["daemon_reload"] for task in _tasks(text) if _is_reload(task)]
    assert reloads == ["{{ restart_unit_daemon_reload | default(true) | bool }}"]


_ROLES_WITH_HANDLERS = sorted(path.parents[1].name for path in _ROLES.glob("*/handlers/main.yml"))


def test_the_roles_were_found() -> None:
    assert {"browser", "redis", "backend", "vnc"} <= set(_ROLES_WITH_HANDLERS)


@pytest.mark.parametrize("role", _ROLES_WITH_HANDLERS)
def test_a_restart_never_runs_before_the_reload_it_needs(role: str) -> None:
    handlers = (_ROLES / role / "handlers" / "main.yml").read_text(encoding="utf-8")
    assert not _early_in(_ROLES / role, handlers), "put `reload systemd` first in handlers/main.yml"


def _early_in(role: Path, handlers: str) -> dict[str, list[tuple[str, str]]]:
    """The findings per task file, by its path in the role: two folders may hold a file of one name."""
    files = sorted((role / "tasks").rglob("*.yml"))
    found = {str(path.relative_to(role)): _too_early(handlers, path.read_text(encoding="utf-8")) for path in files}
    return {name: early for name, early in found.items() if early}


def test_a_clean_file_of_the_same_name_hides_no_finding(tmp_path: Path) -> None:
    for folder, text in (("a", _TASK), ("b", "- name: nothing\n  debug: {}\n")):
        (tmp_path / "tasks" / folder).mkdir(parents=True)
        (tmp_path / "tasks" / folder / "main.yml").write_text(text, encoding="utf-8")
    assert _early_in(tmp_path, _RESTART + _RELOAD) == {"tasks/a/main.yml": [("unit", "restart x")]}


def test_a_quoted_no_is_not_a_reload() -> None:
    restart = _RESTART + '  vars:\n    restart_unit_daemon_reload: "false"\n'
    assert _too_early(restart + _RELOAD, _TASK) == [("unit", "restart x")]


_RESTART = "- name: restart x\n  ansible.builtin.include_tasks: ../../../_shared/tasks/restart_unit.yml\n"
_RELOAD = "- name: reload systemd\n  ansible.builtin.systemd:\n    daemon_reload: true\n"
_TASK = "- name: outer\n  block:\n    - name: unit\n      notify:\n        - reload systemd\n        - restart x\n"


def test_the_wrong_order_is_found_also_inside_a_block() -> None:
    assert _too_early(_RESTART + _RELOAD, _TASK) == [("unit", "restart x")]


@pytest.mark.parametrize(
    "handlers",
    [_RELOAD + _RESTART, _RESTART + "  vars:\n    restart_unit_daemon_reload: true\n" + _RELOAD],
    ids=["reload first", "the restart reloads itself"],
)
def test_a_right_order_passes(handlers: str) -> None:
    assert _too_early(handlers, _TASK) == []
