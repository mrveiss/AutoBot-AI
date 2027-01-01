# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The backend unit is rendered by its role only, and there is one health-check playbook (#24502)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from testkit.ansible_tasks import walk_tasks

jinja2 = pytest.importorskip("jinja2")

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_ROLE = _ANSIBLE / "roles" / "backend"
_UNIT = "autobot-backend.service"
_MODULES = ("ansible.builtin.template", "template", "ansible.builtin.copy", "copy")
# The role's own install and its unit_only entry.
_ROLE_RENDERERS = {"roles/backend/tasks/main.yml", "roles/backend/tasks/unit_only.yml"}


def _writes_the_unit(task: dict) -> bool:
    spec = next((task[name] for name in _MODULES if isinstance(task.get(name), dict)), None)
    if spec is None:
        return False
    items = task.get("loop") if isinstance(task.get("loop"), list) else [""]
    names = {
        str(spec.get(key, "")).replace("{{ item }}", str(item)).rsplit("/", 1)[-1]
        for key in ("src", "dest")
        for item in items
    }
    return bool(names & {_UNIT, f"{_UNIT}.j2"})


def _files_that_write_the_unit(root: Path) -> set[str]:
    found = set()
    for path in root.rglob("*.yml"):
        documents = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]
        tasks = [task for document in documents for task in walk_tasks(document)]
        tasks += [h for task in tasks for h in task.get("handlers") or []]
        if any(_writes_the_unit(task) for task in tasks):
            found.add(path.relative_to(root).as_posix())
    return found


@pytest.mark.parametrize(
    "task",
    [
        "- template: {src: ../roles/backend/templates/autobot-backend.service.j2, dest: /tmp/x}",
        "- ansible.builtin.copy: {content: x, dest: /etc/systemd/system/autobot-backend.service}",
        "- template: {src: '{{ item }}.j2', dest: '/etc/systemd/system/{{ item }}'}\n"
        "  loop: [autobot-backend.service]",
    ],
)
def test_a_second_writer_of_the_unit_is_named(tmp_path: Path, task: str) -> None:
    (tmp_path / "play.yml").write_text("- hosts: all\n  tasks:\n    " + task.replace("\n", "\n    "), "utf-8")

    assert _files_that_write_the_unit(tmp_path) == {"play.yml"}


def test_only_the_backend_role_writes_the_unit() -> None:
    assert _files_that_write_the_unit(_ANSIBLE) == _ROLE_RENDERERS


def test_the_env_playbook_takes_the_unit_from_unit_only() -> None:
    (play,) = yaml.safe_load((_ANSIBLE / "playbooks" / "deploy-backend-env.yml").read_text(encoding="utf-8"))
    includes = [t.get("ansible.builtin.include_role") for t in walk_tasks(play)]

    assert {"name": "backend", "tasks_from": "unit_only"} in includes


def test_the_unit_rendered_with_the_role_defaults_keeps_its_directives() -> None:
    """The updater path: unit_only with the role's defaults, on a 16 GiB host."""
    defaults = yaml.safe_load((_ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))
    context = {key: value for key, value in defaults.items() if "{{" not in str(value)}
    context |= {"backend_install_dir": "/srv/ab/autobot-backend", "backend_code_dir": "/srv/ab/autobot-backend"}
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    environment.filters |= {"dirname": os.path.dirname, "bool": lambda v: str(v).lower() in ("true", "yes", "1")}
    text = (_ROLE / "templates" / f"{_UNIT}.j2").read_text(encoding="utf-8")

    rendered = environment.from_string(text).render(**context, host_memtotal_mb=16384)
    lines = [line for line in rendered.splitlines() if line and not line.startswith("#")]

    code = "/srv/ab/autobot-backend"
    for line in (
        f"User={defaults['backend_user']}",
        f"WorkingDirectory={code}",
        f"EnvironmentFile={code}/.env",
        f"ExecStart={code}/venv/bin/uvicorn main:app --host {defaults['backend_host']} "
        f"--port {defaults['backend_port']} --workers {defaults['backend_workers']} "
        "--timeout-graceful-shutdown 30 --log-config /srv/ab/autobot_shared/uvicorn_log_config.json",
        "TimeoutStopSec=45",
        "TimeoutStartSec=900",
        "MemoryHigh=8192M",
        "MemoryMax=12288M",
        f"StandardOutput=append:{defaults['backend_log_dir']}/backend.log",
    ):
        assert line in lines


def test_one_health_check_playbook_is_left() -> None:
    assert [p.relative_to(_ANSIBLE).as_posix() for p in _ANSIBLE.rglob("health*check.yml")] == [
        "playbooks/health-check.yml"
    ]
    assert 'PLAYBOOK_DIR="$ANSIBLE_DIR/playbooks"' in (_ANSIBLE / "deploy.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "task_name",
    [
        "Read host memory",
        "Count logical CPUs",
        "Check SLM agent service status",
        "Check TLS certificate directory exists",
        "Check CA certificate exists",
        "Check server certificate exists",
        "Check server key exists",
        "Get certificate expiration date",
        "Check Redis connectivity (plain port)",
        "Check Redis connectivity (TLS port)",
        "Verify TLS connection with openssl",
        "GATE | Assert all required services on this host are healthy",
    ],
)
def test_the_health_check_covers_the_checks_of_both(task_name: str) -> None:
    plays = yaml.safe_load((_ANSIBLE / "playbooks" / "health-check.yml").read_text(encoding="utf-8"))

    assert task_name in {task.get("name") for task in walk_tasks(plays)}
