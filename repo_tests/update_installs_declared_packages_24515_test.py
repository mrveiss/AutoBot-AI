# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24515: a node update installs the system packages components declare, through the backend role's own task file."""

from __future__ import annotations

from repo_tests._ansible_tasks import load_tasks, named
from repo_tests._paths import repo_root
from repo_tests.backend_role_tasks import ROLE, load_role_tasks, walk

_UPDATE = "autobot-slm-backend/ansible/playbooks/update-all-nodes.yml"
_FILE = "system_packages"
_TAGS = {"backend", "packages"}


def _update_tasks() -> list[dict]:
    return named(load_tasks(repo_root() / _UPDATE), "Play 2 -")["tasks"]


def _includes_the_file(task: dict) -> bool:
    role = task.get("ansible.builtin.include_role") or {}
    return role.get("name") == "backend" and role.get("tasks_from") == _FILE


def test_the_update_runs_the_roles_file_on_backend_nodes_with_its_tags() -> None:
    found = [task for task in _update_tasks() if _includes_the_file(task)]
    assert len(found) == 1, "the node update no longer installs the declared system packages"

    applied = found[0]["ansible.builtin.include_role"]["apply"]
    assert found[0]["when"] == "'backend' in group_names"
    assert set(found[0]["tags"]) == set(applied["tags"]) == _TAGS
    assert applied["become"] is True


def test_the_update_installs_them_before_the_code_and_the_restart() -> None:
    tasks = _update_tasks()
    step = next(i for i, task in enumerate(tasks) if _includes_the_file(task))
    names = [task.get("name", "") for task in tasks]

    assert step < names.index("[PLAY 2] Backend | Deploy autobot-backend")
    assert step < names.index("[PLAY 2] Backend | Restart service")


def test_the_role_runs_the_same_file_and_holds_no_second_install() -> None:
    main = list(walk(load_role_tasks(f"{ROLE}/tasks/main.yml")))
    included = [task.get("ansible.builtin.include_tasks") for task in main]

    assert any(isinstance(args, dict) and args.get("file") == f"{_FILE}.yml" for args in included)
    assert not [task for task in main if "_backend_declared_packages" in str(task)]


def test_the_package_lists_are_refreshed_only_when_a_package_is_missing() -> None:
    tasks = load_role_tasks(f"{ROLE}/tasks/{_FILE}.yml")
    refresh = [task for task in tasks if (task.get("ansible.builtin.apt") or {}).get("update_cache")]

    assert len(refresh) == 1
    assert "difference(ansible_facts['packages'] | list) | length > 0" in refresh[0]["when"]
