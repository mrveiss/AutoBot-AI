# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ``node`` job labels every machine with its name and roles (#24628)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
jinja2 = pytest.importorskip("jinja2")

_ROLE = Path(__file__).resolve().parents[2] / "ansible" / "roles" / "monitoring"
_TEMPLATE = _ROLE / "templates" / "prometheus.yml.j2"

_HOSTS = {
    "n1": {
        "ansible_host": "first.example.test",
        "node_hostname": 'Desk "one" \\ Ā 🙂',
        "node_roles": ["backend", "redis"],
        "node_roles_declared": ["backend"],
    },
    "n2": {"ansible_host": "second.example.test", "node_roles": ["redis", "vnc"], "node_roles_declared": []},
    "n3": {"ansible_host": "third.example.test"},
}


def _node_job(hosts: dict) -> dict:
    env = jinja2.Environment(trim_blocks=True, undefined=jinja2.ChainableUndefined)
    env.filters["bool"] = bool  # Ansible's filter
    env.filters["to_json"] = json.dumps  # Ansible's filter; the keywords pass through to json
    rendered = env.from_string(_TEMPLATE.read_text(encoding="utf-8")).render(
        groups={"slm_nodes": list(hosts)},
        hostvars=hosts,
        node_exporter_port=9100,
        monitoring_local_host="local.example.test",
        redis_host="redis.example.test",
    )
    (job,) = [j for j in yaml.safe_load(rendered)["scrape_configs"] if j["job_name"] == "node"]
    return job


def test_one_entry_per_machine_with_its_name_and_declared_roles_else_its_roles() -> None:
    assert _node_job(_HOSTS)["static_configs"] == [
        {
            "targets": ["first.example.test:9100"],
            "labels": {"node_name": _HOSTS["n1"]["node_hostname"], "node_roles": "backend"},
        },
        {"targets": ["second.example.test:9100"], "labels": {"node_name": "n2", "node_roles": "redis,vnc"}},
        {"targets": ["third.example.test:9100"], "labels": {"node_name": "n3"}},
    ]


def test_hosts_that_share_an_address_are_one_machine() -> None:
    shared = "first.example.test"
    hosts = {
        "a": {"ansible_host": shared, "node_hostname": "Manager", "node_roles": ["slm-backend", "redis"]},
        "b": {"ansible_host": "second.example.test"},
        "c": {"ansible_host": shared, "node_hostname": "Worker", "node_roles_declared": ["redis", "vnc"]},
        "d": {"ansible_host": shared, "node_hostname": "Manager"},
    }
    assert _node_job(hosts)["static_configs"] == [
        {
            "targets": [f"{shared}:9100"],
            "labels": {"node_name": "Manager, Worker", "node_roles": "slm-backend,redis,vnc"},
        },
        {"targets": ["second.example.test:9100"], "labels": {"node_name": "b"}},
    ]


def test_an_empty_group_still_scrapes_this_machine_without_labels() -> None:
    assert _node_job({})["static_configs"] == [{"targets": ["local.example.test:9100"]}]
