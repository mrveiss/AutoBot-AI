# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16625: Redis replication edits the config file that provisioning writes and the server loads.

The path's one spelling is held by ``repo_tests/redis_config_path_is_canonical_17434_test.py``. This
holds the chain: the redis role writes the file, its drop-in starts the server with it, and every
edit the replication role makes goes to it.
"""

from pathlib import Path

import yaml

_ROLES = Path(__file__).resolve().parents[1] / "ansible" / "roles"
_VARIABLE = "{{ redis_config_file }}"


def _yaml(rel: str):
    return yaml.safe_load((_ROLES / rel).read_text(encoding="utf-8"))


def _tasks(tasks: list[dict]) -> list[dict]:
    """Every task, those inside blocks included."""
    flat: list[dict] = []
    for task in tasks:
        flat.append(task)
        for part in ("block", "rescue", "always"):
            flat += _tasks(task.get(part, []))
    return flat


def _module_args(tasks: list[dict], module: str) -> list[dict]:
    return [task[name] for task in _tasks(tasks) for name in (module, f"ansible.builtin.{module}") if name in task]


def test_the_redis_role_writes_the_file_its_server_is_started_with():
    rendered = [a for a in _module_args(_yaml("redis/tasks/main.yml"), "template") if a["src"] == "redis-stack.conf.j2"]
    assert [args["dest"] for args in rendered] == [_VARIABLE]
    drop_in = (_ROLES / "redis/templates/redis-stack-override.conf.j2").read_text(encoding="utf-8")
    started = [line for line in drop_in.splitlines() if line.startswith("ExecStart=") and line != "ExecStart="]
    assert len(started) == 1 and started[0].endswith(f" {_VARIABLE}")


def test_every_replication_edit_goes_to_that_file():
    edits = _module_args(_yaml("redis-replication/tasks/main.yml"), "lineinfile")
    assert len(edits) >= 10, "the role edits the config with lineinfile"
    assert {args["path"] for args in edits} == {_VARIABLE}
    homes = {_yaml(f"{role}/defaults/main.yml")["redis_config_file"] for role in ("redis", "redis-replication")}
    assert len(homes) == 1, homes
