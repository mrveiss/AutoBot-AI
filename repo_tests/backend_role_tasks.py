# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The backend role's provisioning tasks in the order they run, with the GPU torch step's own files read in (#23757)."""

from __future__ import annotations

from collections.abc import Iterator

import yaml
from repo_tests._paths import repo_root

ROLE = "autobot-slm-backend/ansible/roles/backend"


def load_role_tasks(relative: str) -> list[dict]:
    return yaml.safe_load((repo_root() / relative).read_text(encoding="utf-8"))


def walk(tasks: list[dict] | None) -> Iterator[dict]:
    """*tasks*, and the tasks inside their ``block``, ``rescue`` and ``always``."""
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from walk(task.get(key))


def _followed(task: dict) -> str | None:
    """The GPU torch task file *task* runs, if it runs one."""
    named = (task.get("vars") or {}).get("venv_install_tasks") or task.get("ansible.builtin.include_tasks")
    if isinstance(named, str) and named.rsplit("/", 1)[-1].startswith("gpu_torch"):
        return named.rsplit("/", 1)[-1]
    return None


def provision_tasks(name: str = "main.yml") -> list[dict]:
    found: list[dict] = []
    for task in walk(load_role_tasks(f"{ROLE}/tasks/{name}")):
        found.append(task)
        if followed := _followed(task):
            found.extend(provision_tasks(followed))
    return found
