# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Grafana has one dashboard provider file, and Docker and fleet installs get its policy (#19824).

There were four copies and one inline in a task file, disagreeing on deletion and UI edits. The source
is ``autobot-monitoring/grafana/provisioning``: compose files mount it, and one Ansible task file
writes it to a host, keeping only the provider name already installed there.
"""

from __future__ import annotations

import pytest
import yaml
from jinja2 import Environment
from repo_tests._ansible_tasks import includes_tasks_file, load_tasks, named
from repo_tests._paths import repo_root

from tools.lint._scan_helpers import tracked_paths

_ROOT = repo_root()
_ANSIBLE = "autobot-slm-backend/ansible"
_SOURCE = "autobot-monitoring/grafana/provisioning/dashboards/dashboards.yml"
_HOME = f"{_ANSIBLE}/roles/monitoring/tasks/grafana_provisioning.yml"
_LOKI = "autobot-infrastructure/shared/config/logging/loki/docker-compose-loki.yml"
_CALLERS = (
    f"{_ANSIBLE}/roles/monitoring/tasks/grafana.yml",
    f"{_ANSIBLE}/roles/slm_manager/tasks/grafana.yml",
    f"{_ANSIBLE}/migrate-grafana-to-vm.yml",
    f"{_ANSIBLE}/playbooks/update-all-nodes.yml",
)


def _yaml(rel: str) -> dict:
    return yaml.safe_load((_ROOT / rel).read_text(encoding="utf-8"))


def _declares_a_provider(text: str) -> bool:
    """A dashboard provider file or inline copy: the two keys only such a block has together."""
    return "providers:" in text and ("disableDeletion" in text or "type: file" in text)


def test_the_policy_keeps_provisioned_dashboards() -> None:
    (provider,) = _yaml(_SOURCE)["providers"]
    assert provider["disableDeletion"] is True
    assert provider["allowUiUpdates"] is False


def test_no_second_provider_is_written_anywhere() -> None:
    rels = tracked_paths(_ROOT, "*.yml", "*.yaml", "*.j2")
    assert len(rels) > 300, f"only {len(rels)} files listed; an empty sweep finds nothing"
    found = [r for r in rels if _declares_a_provider((_ROOT / r).read_text(encoding="utf-8", errors="replace"))]
    assert found == [_SOURCE]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("providers:\n  - name: x\n    disableDeletion: false\n", True),
        ("content: |\n  providers:\n    - type: file\n", True),
        ("providers:\n  - openai\n", False),
    ],
)
def test_the_sweep_knows_a_provider_when_it_sees_one(text: str, found: bool) -> None:
    assert _declares_a_provider(text) is found


def test_the_docker_stacks_mount_the_source() -> None:
    monitoring = _yaml("docker-compose.yml")["services"]["autobot-grafana"]["volumes"]
    assert "./autobot-monitoring/grafana/provisioning:/etc/grafana/provisioning:ro" in monitoring
    mounts = [v.split(":") for v in _yaml(_LOKI)["services"]["grafana"]["volumes"]]
    (host,) = [m[0] for m in mounts if m[1].startswith("/etc/grafana/provisioning/dashboards")]
    assert ((_ROOT / _LOKI).parent / host).resolve() == (_ROOT / _SOURCE).resolve()


@pytest.mark.parametrize("caller", _CALLERS)
def test_each_ansible_path_reaches_the_one_task_file(caller: str) -> None:
    assert includes_tasks_file(_yaml(caller), "grafana_provisioning.yml")


def test_the_updater_leaves_a_host_without_the_provider_alone() -> None:
    plays = _yaml(f"{_ANSIBLE}/playbooks/update-all-nodes.yml")
    (task,) = [t for p in plays for t in p.get("tasks", []) if includes_tasks_file([t], "grafana_provisioning.yml")]
    assert task["vars"]["grafana_provisioning_create"] is False
    block = named(load_tasks(_ROOT / _HOME), "Provision dashboards from the one source")
    assert "_grafana_provider_file.stat.exists or" in block["when"]


def _written(installed: str) -> dict:
    """The provider file the task writes over *installed*, its Jinja evaluated with Ansible's filters stood in."""
    block = named(load_tasks(_ROOT / _HOME), "Provision dashboards from the one source")["block"]
    task = named(block, "Write the dashboard provider")
    env = Environment(autoescape=False)  # nosec B701  # renders YAML for a test, never HTML
    env.filters["combine"] = lambda first, second: {**first, **second}
    env.filters["b64decode"] = lambda value: value  # the stand-in content below is already text
    env.filters["from_yaml"] = yaml.safe_load
    env.filters["to_nice_yaml"] = yaml.safe_dump
    names = {"_grafana_provider_source": _yaml(_SOURCE), "_grafana_installed_provider": {"content": installed}}
    for key, expression in task["vars"].items():
        names[key] = env.compile_expression(expression.strip()[2:-2])(**names)
    return yaml.safe_load(env.from_string(task["ansible.builtin.copy"]["content"]).render(**names))


def _installed(*providers: tuple[str, str]) -> str:
    """A provider file on a host: ``(name, scan path)`` for each provider, deletion and edits open."""
    return yaml.safe_dump(
        {
            "apiVersion": 1,
            "providers": [
                {"name": name, "disableDeletion": False, "allowUiUpdates": True, "options": {"path": path}}
                for name, path in providers
            ],
        }
    )


_SCANNED = "/var/lib/grafana/dashboards"
_THEIRS = ("Operator", "/srv/operator-dashboards")


@pytest.mark.parametrize(
    ("installed", "name"),
    [
        ("", "AutoBot Dashboards"),
        ("apiVersion: 1\n", "AutoBot Dashboards"),
        ("apiVersion: 1\nproviders: []\n", "AutoBot Dashboards"),
        ("apiVersion: 1\nproviders:\n", "AutoBot Dashboards"),
        (_installed(("default", _SCANNED)), "default"),
        (_installed(("AutoBot", _SCANNED)), "AutoBot"),
        (_installed(("AutoBot Dashboards", "/srv/moved")), "AutoBot Dashboards"),
    ],
    ids=["empty-file", "no-providers-key", "empty-list", "null-list", "default", "autobot", "path-moved"],
)
def test_a_host_gets_the_source_policy_and_keeps_its_provider_name(installed: str, name: str) -> None:
    expected = _yaml(_SOURCE)
    expected["providers"][0]["name"] = name
    assert _written(installed) == expected


@pytest.mark.parametrize(
    ("providers", "ours"),
    [
        ([("default", _SCANNED), _THEIRS], "default"),
        ([_THEIRS, ("AutoBot", _SCANNED)], "AutoBot"),
        ([_THEIRS], "AutoBot Dashboards"),
    ],
    ids=["ours-first", "ours-second", "theirs-only"],
)
def test_a_provider_an_operator_added_survives(providers: list, ours: str) -> None:
    written = _written(_installed(*providers))["providers"]
    assert [p["name"] for p in written] == [ours, _THEIRS[0]]
    assert written[0]["disableDeletion"] is True
    assert written[1] == yaml.safe_load(_installed(_THEIRS))["providers"][0]


def test_a_provider_without_options_is_kept() -> None:
    written = _written("providers:\n  - name: Bare\n")["providers"]
    assert [p["name"] for p in written] == ["AutoBot Dashboards", "Bare"]


def test_the_manager_role_restarts_grafana_by_its_own_handler() -> None:
    role = f"{_ANSIBLE}/roles/slm_manager"
    task = named(load_tasks(_ROOT / f"{role}/tasks/grafana.yml"), "Configure dashboard provisioning")
    handler = task["vars"]["grafana_restart_handler"]
    assert handler in {h["name"] for h in load_tasks(_ROOT / f"{role}/handlers/main.yml")}
    block = named(load_tasks(_ROOT / _HOME), "Provision dashboards from the one source")["block"]
    assert "grafana_restart_handler" in named(block, "Write the dashboard provider")["notify"]
