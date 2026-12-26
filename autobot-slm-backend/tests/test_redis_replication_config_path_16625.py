# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16625: Redis replication edits the config file that provisioning writes and the server loads.

The redis role writes the file, its drop-in starts the server with it, and every edit the replication
role makes goes to it. No other ``/etc/redis*.conf`` is named in the SLM's playbooks or services.
``playbooks/deploy-database.yml`` builds another path from ``redis_config_dir``; it cannot run (#17441).
"""

import re
from pathlib import Path

import yaml

from autobot_shared.testfile_names import is_test_filename

_SLM = Path(__file__).resolve().parents[1]
_ROLES = _SLM / "ansible" / "roles"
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


def test_the_slm_names_no_other_redis_config_file():
    written = _yaml("redis/defaults/main.yml")["redis_config_file"]
    named: dict[str, set[str]] = {}
    for folder, suffixes in (("ansible", {".yml", ".j2"}), ("services", {".py"}), ("api", {".py"})):
        for path in (_SLM / folder).rglob("*"):
            if path.suffix not in suffixes or is_test_filename(path.name) or not path.is_file():
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
            code = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
            for spelling in re.findall(r"/etc/redis[\w./-]*\.conf\b", code):
                named.setdefault(spelling, set()).add(path.relative_to(_SLM).as_posix())
    assert "ansible/enable-tls.yml" in named.get(written, set()), "the search reaches the TLS playbook"
    assert set(named) == {written}, named
