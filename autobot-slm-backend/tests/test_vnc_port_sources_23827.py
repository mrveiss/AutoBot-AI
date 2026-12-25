# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The playbooks agree on the VNC port and on the node that serves it (#23827)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from autobot_shared.ssot_config import PortConfig

yaml = pytest.importorskip("yaml")
jinja2 = pytest.importorskip("jinja2")

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_HOST_VAR = re.compile(r"""hostvars\[[^\]]+\]\[['"](\w*vnc\w*port\w*|\w*rfb\w*)['"]\]""")


def _load(rel: str) -> Any:
    return yaml.safe_load((_ANSIBLE / rel).read_text(encoding="utf-8"))


def _render(template: str, **variables: Any) -> str:
    return jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(template).render(**variables)


def test_every_vnc_port_read_from_another_host_is_recorded_on_that_host() -> None:
    facts = [task.get("ansible.builtin.set_fact", {}) for task in _load("roles/vnc/tasks/verify.yml")]
    recorded = {name for fact in facts for name in fact}
    playbooks = sorted((_ANSIBLE / "playbooks").glob("*.yml"))
    read = {name for path in playbooks for name in _HOST_VAR.findall(path.read_text(encoding="utf-8"))}
    assert read == {"vnc_verified_rfb_port"}, "a name the inventory does not define fails at the end of a deployment"
    assert read <= recorded


def test_the_old_read_is_seen() -> None:
    """Control: the form that read a name nothing defined."""
    assert _HOST_VAR.findall("{{ hostvars['autobot-browser']['vnc_port'] }}") == ["vnc_port"]


def _vnc_access(**variables: Any) -> str:
    (play,) = [p["vars"] for p in _load("playbooks/deploy-full.yml") if "_vnc_access" in p.get("vars", {})]
    return _render(play["_vnc_access"], _vnc_node=_render(play["_vnc_node"], **variables), **variables).strip()


def test_the_summary_names_the_node_that_serves_the_desktop() -> None:
    verified = {"desk": {"ansible_host": "desk.invalid", "vnc_verified_rfb_port": 5907}}
    assert _vnc_access(groups={"vnc_nodes": ["desk"]}, hostvars=verified) == "vnc://desk.invalid:5907"


@pytest.mark.parametrize("groups", [{}, {"vnc_nodes": []}, {"vnc_nodes": ["desk"]}])
def test_the_summary_does_not_fail_without_a_checked_desktop(groups: dict[str, list[str]]) -> None:
    assert _vnc_access(groups=groups, hostvars={"desk": {}}) == "not checked in this run"


def test_the_health_check_tests_vnc_only_where_the_role_is_active() -> None:
    (play,) = [p for p in _load("playbooks/health-check.yml") if "is_vnc" in p.get("vars", {})]
    assert "role_vnc_active" in play["vars"]["is_vnc"]
    include = {"name": "vnc", "tasks_from": "verify"}
    ports = [t for t in play["tasks"] if include.items() <= t.get("ansible.builtin.include_role", {}).items()]
    service = [t for t in play["tasks"] if t.get("register") == "vnc_service_status"]
    assert [t["when"] for t in ports + service] == ["is_vnc | bool"] * 2


def test_the_playbooks_name_the_service_the_role_installs() -> None:
    installed = _load("roles/vnc/defaults/main.yml")["vnc_service_name"]
    files = [_ANSIBLE / "deploy.sh", *(_ANSIBLE / "playbooks").glob("*.yml")]
    found = {
        name for p in files for name in re.findall(r"name[:=] ?([\w-]*vnc-server)\b", p.read_text(encoding="utf-8"))
    }
    assert found == {installed}


@pytest.mark.parametrize("display", [":1", ":3", 1])
def test_both_roles_derive_the_raw_port_from_the_display(display: Any) -> None:
    number = int(str(display).lstrip(":"))
    base = PortConfig.model_fields["vnc_base"].default
    browser = _load("roles/browser/defaults/main.yml")
    assert _render(browser["vnc_rfb_port"], vnc_rfb_base_port=base, vnc_display=display) == str(base + number)
    vnc = _load("roles/vnc/vars/main.yml")
    assert _load("inventory/group_vars/all.yml")["vnc_rfb_base_port"] == base
    assert _render(vnc["vnc_rfb_port"], vnc_rfb_base_port=base, vnc_display=number) == str(base + number)


def test_no_role_states_a_vnc_port_of_its_own() -> None:
    """The inventory's shared file is the one home; a role value would outrank it or hide it."""
    ports = {str(PortConfig.model_fields[name].default) for name in ("vnc", "vnc_base", "vnc_server")}
    stated = re.compile(rf"^[^#\n]*\b(?:{'|'.join(ports)})\b", re.MULTILINE)
    planes = [p for plane in ("defaults", "vars") for p in _ANSIBLE.glob(f"roles/*/{plane}/main.yml")]
    assert len(planes) > 20, "the scan does not reach the roles"
    assert [str(p.relative_to(_ANSIBLE)) for p in planes if stated.search(p.read_text(encoding="utf-8"))] == []
    assert stated.search("vnc: 5900  # x") and not stated.search("# display :1 is 5901")


def test_one_name_no_longer_means_three_ports() -> None:
    named = re.compile(r"(?<![\w.])vnc_port(?!\w)")
    files = [p for p in _ANSIBLE.rglob("*") if p.is_file() and p.suffix in {".yml", ".j2"}]
    assert len(files) > 100, "the scan does not reach the playbooks"
    assert [str(p.relative_to(_ANSIBLE)) for p in files if named.search(p.read_text(encoding="utf-8"))] == []
