# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20750: the builtin updater and the installer both ensure the SLM's signing key, and no caller skips signing."""

from __future__ import annotations

import re
from pathlib import Path

import jinja2
import pytest
import yaml

from autobot_shared.testfile_names import is_test_filename

_SLM = Path(__file__).resolve().parents[1]
_ANSIBLE = _SLM / "ansible"
_ENSURE = "service_signing_key.yml"


def _yaml(relative: str) -> list:
    return yaml.safe_load((_ANSIBLE / relative).read_text(encoding="utf-8"))


def _play(playbook: str, start: str) -> dict:
    return next(play for play in _yaml(playbook) if str(play.get("name", "")).startswith(start))


def _index(tasks: list, fragment: str) -> int:
    return next(i for i, task in enumerate(tasks) if fragment in str(task.get("name", "")))


def _ensures(task: dict) -> bool:
    return (task.get("ansible.builtin.include_role") or {}).get("tasks_from") == _ENSURE


def test_the_updater_ensures_the_key_after_the_dependencies_and_before_the_slm_restarts() -> None:
    tasks = _play("playbooks/update-all-nodes.yml", "Play 1 - ")["tasks"]
    at = next(i for i, task in enumerate(tasks) if _ensures(task))
    assert _index(tasks, "Install Python dependencies") < at < _index(tasks, "SLM | Restart backend service")


def test_the_installer_ensures_the_key_between_the_data_layer_and_the_backend() -> None:
    plays = _yaml("playbooks/provision-fleet-roles.yml")
    at = next(i for i, play in enumerate(plays) if any(_ensures(task) for task in play.get("tasks", [])))
    names = [str(play.get("name", "")) for play in plays]
    assert plays[at]["hosts"] == "slm_server"
    data = next(i for i, name in enumerate(names) if "Data Layer" in name)
    assert data < at < next(i for i, name in enumerate(names) if name.endswith("Backend"))


def test_the_update_summary_says_where_the_key_stands() -> None:
    text = (_ANSIBLE / "playbooks" / "update-all-nodes.yml").read_text(encoding="utf-8")
    assert "slm_service_key_report" in text and "SLM signing key: {{ slm_service_key_lines" in text


def test_the_step_cannot_fail_a_run_and_hides_what_it_reads() -> None:
    unit = next(task for task in _yaml(f"roles/slm_manager/tasks/{_ENSURE}") if "block" in task)
    assert unit["rescue"]
    assert all(task.get("no_log") is True for task in unit["block"])
    signer = _yaml("_shared/tasks/sign_slm_request.yml")
    touching = [task for task in signer if "ansible.builtin.fail" not in task]
    assert len(touching) == 2 and all(task.get("no_log") is True for task in touching)


@pytest.mark.parametrize(
    "redis_nodes, redis_host, expected",
    [
        (["slm"], None, "loopback"),  # one machine, as the updater's inventory lists it
        (["db"], None, "db-address"),  # Redis elsewhere and no redis_host: never the loopback default
        (["db"], "named", "named"),
        ([], None, ""),
        (["slm", "db"], None, ""),
    ],
)
def test_the_step_asks_the_fleets_one_redis_or_none(redis_nodes, redis_host, expected) -> None:
    unit = next(task for task in _yaml(f"roles/slm_manager/tasks/{_ENSURE}") if "block" in task)
    template = unit["block"][0]["ansible.builtin.set_fact"]["_slm_signing_redis_host"]
    names = {
        "groups": {"redis": redis_nodes} if redis_nodes else {},
        "hostvars": {"db": {"ansible_host": "db-address"}},
        "inventory_hostname": "slm",
        "slm_manager_redis_host": redis_host or "loopback",  # the role default: redis_host, else loopback
    }
    if redis_host:
        names["redis_host"] = redis_host
    assert jinja2.Environment(autoescape=True).from_string(template).render(names).strip() == expected
    ensure = next(task for task in unit["block"] if "ansible.builtin.command" in task)
    assert ensure["environment"]["REDIS_HOST"] == "{{ _slm_signing_redis_host }}"
    assert ensure["when"] == "_slm_signing_redis_host | length > 0"


@pytest.mark.parametrize(
    "holder, used, expected",
    [
        ("db", "db-address", "db-address"),
        ("db", "127.0.0.1", ""),  # kept from an earlier update: a key in the other Redis would sign nothing
        ("slm", "127.0.0.1", "127.0.0.1"),
        ("slm", "slm-address", "127.0.0.1"),
        ("slm", "elsewhere", ""),
    ],
)
def test_the_step_asks_the_named_redis_node_only_when_the_slm_uses_it(holder, used, expected) -> None:
    """#24030: the SLM is in the `redis` group too, so on a split fleet the group alone cannot tell."""
    unit = next(task for task in _yaml(f"roles/slm_manager/tasks/{_ENSURE}") if "block" in task)
    step = unit["block"][0]
    names = {
        "groups": {"redis": ["db", "slm"]},
        "inventory_hostname": "slm",
        "ansible_host": "slm-address",
        "slm_manager_redis_host": used,
        "fleet_redis_node": holder,
        "fleet_redis_host": f"{holder}-address",
    }
    environment = jinja2.Environment(autoescape=True)
    for name, text in step["vars"].items():
        names[name] = environment.compile_expression(text.strip().removeprefix("{{").removesuffix("}}"))(**names)
    template = step["ansible.builtin.set_fact"]["_slm_signing_redis_host"]
    assert environment.from_string(template).render(names).strip() == expected


def test_every_internal_route_a_playbook_calls_is_signed() -> None:
    calls = 0
    for path in sorted((_ANSIBLE / "_shared" / "tasks").glob("realign_internal_api_key_*.yml")):
        tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
        for task in [inner for outer in tasks for inner in outer.get("block", [outer])]:
            request = task.get("ansible.builtin.uri")
            if request and "/api/internal/" in request["url"]:
                calls += 1
                assert "slm_signed_headers" in request["headers"], task["name"]
    assert calls == 4


def test_the_unit_names_the_secrets_file_the_running_slm_reads_a_new_key_from() -> None:
    unit = (_ANSIBLE / "roles/slm_manager/templates/autobot-slm-backend.service.j2").read_text(encoding="utf-8")
    assert 'Environment="SLM_SECRETS_FILE={{ slm_credentials_dir }}/{{ slm_credentials_file }}"' in unit


def test_a_key_rotation_and_a_reinstall_leave_this_key_alone() -> None:
    """The rotation would write only the Redis copy; a reinstall rewrites the secrets file."""
    repo = _SLM.parent
    generator = repo / "autobot-infrastructure" / "shared" / "scripts" / "generate_service_keys.py"
    ids = re.findall(r'"id": "([\w-]+)"', generator.read_text(encoding="utf-8"))
    assert "main-backend" in ids and "slm-backend" not in ids
    installer = (repo / "install.sh").read_text(encoding="utf-8")
    assert installer.index("slm_service_key=$(grep") < installer.index("(umask 077; cat >")
    assert 'echo "SLM_SERVICE_KEY=${slm_service_key}" >> "${SECRETS_FILE}"' in installer


def test_no_slm_service_sends_an_unsigned_request_to_an_internal_route() -> None:
    """The approval queue's callers used `internal_headers()`; only the shared client may, for its other routes."""
    users = [
        path.name
        for path in sorted((_SLM / "services").glob("*.py"))
        if not is_test_filename(path.name) and "node_proxy.internal_headers(" in path.read_text(encoding="utf-8")
    ]
    assert users == ["main_backend_client.py"]
