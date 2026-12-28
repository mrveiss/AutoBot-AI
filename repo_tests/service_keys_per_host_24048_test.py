# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24048: a host gets the key of each service it runs, whether that is none, one or several.

Real ansible-playbook runs of ``roles/service_auth/tasks/service-ids.yml`` with the role's own services. They skip on
a runner without ansible; ansible-role-facts-test.yml runs them with the fleet's version and fails on a skip. The
tasks that write the key files need root, so that each of them runs once per service is read from the files.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404  # runs ansible-playbook on a generated local playbook
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_ROLE = repo_root() / "autobot-slm-backend" / "ansible" / "roles" / "service_auth"
_ROTATE = repo_root() / "autobot-slm-backend" / "ansible" / "playbooks" / "rotate-service-keys.yml"
_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible not installed")


def _services_of(tmp_path: Path, *groups: str) -> list[str]:
    """What the task file finds for a host that is in *groups*, and what a loop over it then does."""
    out = tmp_path / "out.json"
    tasks = [
        {"ansible.builtin.include_tasks": str(_ROLE / "tasks" / "service-ids.yml")},
        {
            "ansible.builtin.file": {"path": f"{tmp_path}/{{{{ service_id }}}}.env", "state": "touch", "mode": "0600"},
            "loop": "{{ service_ids }}",
            "loop_control": {"loop_var": "service_id"},
        },
        {"ansible.builtin.copy": {"dest": str(out), "content": "{{ service_ids | to_json }}", "mode": "0600"}},
    ]
    host = {"ansible_connection": "local", "ansible_become": False}
    children = {name: {"hosts": {"localhost": {}}} for name in ("some-other-group", *groups)}
    inventory = {"all": {"hosts": {"localhost": host}, "children": children}}
    play = {
        "hosts": "localhost",
        "gather_facts": False,
        "vars_files": [str(_ROLE / "defaults" / "main.yml")],
        "tasks": tasks,
    }
    (tmp_path / "inv.yml").write_text(yaml.safe_dump(inventory), encoding="utf-8")
    (tmp_path / "p.yml").write_text(yaml.safe_dump([play]), encoding="utf-8")
    ansible = shutil.which("ansible-playbook")
    assert ansible is not None
    env = {
        "ANSIBLE_LOG_PATH": str(tmp_path / "a.log"),
        "HOME": str(tmp_path),
        "PATH": f"{Path(ansible).parent}:/usr/bin:/bin:/usr/local/bin",
    }
    cmd = [ansible, "-i", str(tmp_path / "inv.yml"), str(tmp_path / "p.yml")]
    done = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180, check=False)  # nosec B603
    assert done.returncode == 0, done.stdout + done.stderr
    found = json.loads(out.read_text(encoding="utf-8"))
    assert sorted(path.stem for path in tmp_path.glob("*.env")) == sorted(found)
    return found


@_ansible
@pytest.mark.parametrize(
    ("groups", "services"),
    [
        ((), []),
        (("npu",), ["npu-worker"]),
        (("backend", "npu"), ["main-backend", "npu-worker"]),
    ],
    ids=["none", "one", "two"],
)
def test_a_host_has_the_services_of_its_groups(tmp_path: Path, groups: tuple, services: list) -> None:
    assert _services_of(tmp_path, *groups) == services


def _text(data: object) -> str:
    return yaml.safe_dump(data, width=10_000)


def _facts(task: dict) -> dict:
    return task.get("ansible.builtin.set_fact", {})


def _tasks(path: Path) -> list[dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [task for entry in data for task in entry.get("tasks", [entry])]


@pytest.mark.parametrize("path", [_ROLE / "tasks" / "deploy-keys.yml", _ROTATE], ids=lambda path: path.stem)
def test_every_task_that_names_a_service_runs_once_for_each(path: Path) -> None:
    named = [task for task in _tasks(path) if "service_id" in _text(task).replace("service_ids", "")]
    assert len(named) >= 3
    for task in named:
        loop, variable = str(task.get("loop", "")), task.get("loop_control", {}).get("loop_var")
        over_services = loop == "{{ service_ids }}" and variable == "service_id"
        over_results = loop.endswith(".results }}") and f"{variable}.service_id" in _text(task)
        assert over_services or over_results, task["name"]


def test_a_key_file_holds_the_key_of_its_own_service() -> None:
    (deploy,) = [task for task in _tasks(_ROLE / "tasks" / "deploy-keys.yml") if "ansible.builtin.template" in task]
    assert deploy["ansible.builtin.template"]["dest"].endswith("/{{ service_id }}.env")
    assert deploy["vars"]["service_key"] == "{{ _service_keys_config.services[service_id].key }}"


def test_the_fact_with_every_key_is_not_logged() -> None:
    facts = [task for task in _tasks(_ROLE / "tasks" / "deploy-keys.yml") if "_service_keys_config" in _facts(task)]
    assert [task.get("no_log") for task in facts] == [True]


def test_the_file_with_the_override_token_is_neither_logged_nor_shown_as_a_diff() -> None:
    lines = {
        task["name"]: (task["ansible.builtin.lineinfile"], task)
        for task in _tasks(_ROLE / "tasks" / "configure-enforcement.yml")
        if "ansible.builtin.lineinfile" in task
    }
    assert lines and all(module["path"].endswith("/service-auth.env") for module, _task in lines.values())
    assert [name for name, (_module, task) in lines.items() if task.get("diff") is not False] == []
    token = [task for module, task in lines.values() if "service_auth_override_token" in module["line"]]
    assert [task.get("no_log") for task in token] == [True]


def test_each_play_that_uses_the_services_determines_them_first() -> None:
    plays = [play for play in yaml.safe_load(_ROTATE.read_text(encoding="utf-8")) if "service_ids" in _text(play)]
    assert len(plays) == 2
    for play in plays:
        first = play["tasks"][0].get("ansible.builtin.include_role", {})
        assert (first.get("name"), first.get("tasks_from")) == ("service_auth", "service-ids.yml"), play["name"]
