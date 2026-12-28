# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A role deployment tells Ansible which other roles the host runs (#24073).

The clean-up tasks remove a component's directory where its ``role_*_active`` fact is false. A run that named only
the host made every fact false. These tests evaluate the real expressions of ``group_vars/all.yml`` with what the
deployment's inventory gives them, so they ask what the clean-up asks.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest
import yaml

from services import deploy_inventory, temp_inventory

_ANSIBLE = Path(__file__).resolve().parents[2] / "ansible"
_GATE = _ANSIBLE / "roles" / "_shared" / "tasks" / "clean_wrong_node_dir.yml"
_HOST = "192.0.2.10"
_MANAGER = ["slm-backend", "slm-frontend", "slm-database", "slm-agent"]


class _Tolerant(yaml.SafeLoader):
    """Reads a vars file whatever Ansible tags its values carry."""


_Tolerant.add_multi_constructor("!", lambda _loader, _suffix, _node: None)


def _environment() -> jinja2.Environment:
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, autoescape=False)
    env.filters["bool"] = lambda value: str(value).strip().lower() in ("true", "yes", "on", "1")
    return env


def _scope(node: SimpleNamespace, deploying: list[str], monkeypatch, tmp_path) -> dict:
    """The variables Ansible has for the host: its host variables, and the groups of the written inventory."""
    monkeypatch.setattr(temp_inventory, "ANSIBLE_LOCAL_TMP", str(tmp_path / "ansible_tmp"))

    async def read() -> dict:
        async with deploy_inventory.role_deploy_inventory(node, deploying, _ANSIBLE) as inventory:
            return yaml.safe_load(await asyncio.to_thread(inventory.read_text, encoding="utf-8"))["all"]

    document = asyncio.run(read())
    groups = {name: list(group["hosts"]) for name, group in document["children"].items()}
    return {"inventory_hostname": _HOST, "groups": groups, **document["hosts"][_HOST]}


def _facts(scope: dict) -> dict[str, str]:
    """Every ``role_*_active`` fact and the ChromaDB owner, rendered from their one definition."""
    text = (_ANSIBLE / "inventory" / "group_vars" / "all.yml").read_text(encoding="utf-8")
    definitions = yaml.load(text, Loader=_Tolerant)  # noqa: S506
    names = [key for key in definitions if key.startswith("role_") and key.endswith("_active")]
    assert "role_slm_active" in names, "the facts were not read"
    facts = {name: _environment().from_string(definitions[name]).render(**scope) for name in names}
    owner = _environment().from_string(definitions["chromadb_service_owner"]).render(**facts)
    return {**facts, "chromadb_service_owner": owner}


def _node(roles=(), detected=()) -> SimpleNamespace:
    return SimpleNamespace(ip_address=_HOST, roles=list(roles), detected_roles=list(detected))


def _active(facts: dict[str, str]) -> set[str]:
    return {name for name, value in facts.items() if value == "True"}


@pytest.mark.parametrize("node", [_node(_MANAGER), _node((), _MANAGER)], ids=["declared", "only-detected"])
def test_a_frontend_on_the_managers_host_leaves_the_manager_active(node, monkeypatch, tmp_path) -> None:
    facts = _facts(_scope(node, ["frontend"], monkeypatch, tmp_path))
    assert {"role_slm_active", "role_frontend_active"} <= _active(facts)
    assert facts["role_browser_active"] == "False", "a role the host does not run stays inactive"


def test_every_role_of_a_shared_host_stays_active(monkeypatch, tmp_path) -> None:
    node = _node(["backend", "frontend", "npu-worker"], ["browser-service"])
    active = _active(_facts(_scope(node, ["ai-stack"], monkeypatch, tmp_path)))
    expected = {"backend", "frontend", "npu_worker", "browser", "ai_stack"}
    assert {f"role_{name}_active" for name in expected} <= active


@pytest.mark.parametrize("node", [_node(["redis"]), _node((), ["redis"])], ids=["declared", "only-detected"])
def test_an_ai_stack_on_the_redis_host_does_not_take_chromadb(node, monkeypatch, tmp_path) -> None:
    facts = _facts(_scope(node, ["ai-stack"], monkeypatch, tmp_path))
    assert facts["chromadb_service_owner"] == "redis"


def test_an_ai_stack_alone_owns_chromadb(monkeypatch, tmp_path) -> None:
    facts = _facts(_scope(_node(["slm-agent"]), ["ai-stack"], monkeypatch, tmp_path))
    assert facts["chromadb_service_owner"] == "ai-stack"


def test_a_borrowed_role_joins_the_hosts_own_roles_in_both_directions(monkeypatch, tmp_path) -> None:
    """Blue-green: green borrows the backend, and a rollback puts it back on blue, which no longer declares it."""
    green = _facts(_scope(_node(["frontend"]), ["backend"], monkeypatch, tmp_path))
    blue = _facts(_scope(_node(["browser-service"]), ["backend"], monkeypatch, tmp_path))
    assert {"role_frontend_active", "role_backend_active"} <= _active(green)
    assert {"role_browser_active", "role_backend_active"} <= _active(blue)


def _token(scope: dict, fact: str) -> str:
    """What the clean-up task makes of *fact*, rendered from its own template."""
    tasks = yaml.safe_load(_GATE.read_text(encoding="utf-8"))
    template = tasks[0]["ansible.builtin.set_fact"]["_wrong_node_gate"]["token"]
    env = _environment()
    env.globals["lookup"] = lambda _kind, name, default="": {**scope, **_facts(scope)}.get(name, default)
    return env.from_string(template).render(role_check_fact=fact, **scope).strip()


def test_a_host_with_no_known_role_never_reads_as_not_belonging(monkeypatch, tmp_path) -> None:
    """An empty list means nothing was reported yet, so the clean-up gets no answer and keeps the directory."""
    unknown = _scope(_node(), ["frontend"], monkeypatch, tmp_path)
    assert _facts(unknown)["role_slm_active"] == "False" and _token(unknown, "role_slm_active") == ""
    known = _scope(_node(["backend"]), ["frontend"], monkeypatch, tmp_path)
    assert _token(known, "role_slm_active") == "false", "with known roles the clean-up still works"
    assert _token(known, "role_backend_active") == "true"
