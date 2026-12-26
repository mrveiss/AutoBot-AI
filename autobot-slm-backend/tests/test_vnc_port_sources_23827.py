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
    return _render(play["_vnc_access"], **variables).strip()


def test_the_summary_names_the_node_that_serves_the_desktop() -> None:
    """By the port its check recorded, so a desktop declared with the role and not in ``vnc_nodes`` counts too."""
    hosts = {"web": {}, "desk": {"ansible_host": "desk.invalid", "vnc_verified_rfb_port": 5907}}
    assert _vnc_access(groups={"all": list(hosts)}, hostvars=hosts) == "vnc://desk.invalid:5907"


@pytest.mark.parametrize("groups", [{}, {"all": []}, {"all": ["desk"]}])
def test_the_summary_does_not_fail_without_a_checked_desktop(groups: dict[str, list[str]]) -> None:
    assert _vnc_access(groups=groups, hostvars={"desk": {}}) == "not checked in this run"


def test_the_health_check_tests_vnc_only_where_the_role_is_active() -> None:
    (play,) = [p for p in _load("playbooks/health-check.yml") if "is_vnc" in p.get("vars", {})]
    assert "role_vnc_active" in play["vars"]["is_vnc"]
    included = {t["ansible.builtin.include_role"]["tasks_from"]: t["when"] for t in _vnc_includes(play)}
    assert included == {"service": "is_vnc | bool", "verify": "is_vnc | bool"}


def _vnc_includes(play: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in play.get("tasks", []) if t.get("ansible.builtin.include_role", {}).get("name") == "vnc"]


def test_the_full_deployment_installs_the_desktop_before_it_checks_it() -> None:
    plays = _load("playbooks/deploy-full.yml")
    (install,) = [i for i, play in enumerate(plays) if _vnc_includes(play)]
    (check,) = [i for i, play in enumerate(plays) if play.get("import_playbook") == "health-check.yml"]
    assert install < check
    assert plays[install]["hosts"] == "all"
    assert {t["when"] for t in _vnc_includes(plays[install])} == {"role_vnc_active | default(false) | bool"}
    steps = [t["ansible.builtin.include_role"].get("tasks_from", "main") for t in _vnc_includes(plays[install])]
    assert steps == ["main", "firewall"]


def test_no_playbook_names_the_vnc_service_itself() -> None:
    """An inventory may rename the unit, and only the role knows the name."""
    stated = re.compile(r"""(?:name[:=] ?|^\s*- ["']?)[\w-]*vnc-server\b(?!["']? *:)""", re.MULTILINE)
    files = [_ANSIBLE / "deploy.sh", *(_ANSIBLE / "playbooks").glob("*.yml")]
    naming = [p.name for p in files if stated.search(p.read_text(encoding="utf-8"))]
    assert naming == ["deploy-native-services.yml"], "that one installs a unit of its own by this name"
    assert stated.search('      loop:\n        - "autobot-vnc-server"\n')
    assert stated.search("        name: vnc-server") and stated.search('-a "name=autobot-vnc-server state=started"')


def test_deploy_sh_starts_and_stops_both_units_on_every_desktop() -> None:
    script = (_ANSIBLE / "deploy.sh").read_text(encoding="utf-8")
    assert re.findall(r'"vnc-service-control\.yml".*vnc_service_state=(\w+)', script) == ["started", "stopped"]
    assert "ansible vnc_nodes" not in script, "a desktop declared with the role need not be in that group"
    (play,) = _load("playbooks/vnc-service-control.yml")
    assert play["hosts"] == "all"
    assert [t["when"] for t in _vnc_includes(play)] == ["role_vnc_active | default(false) | bool"]
    steps = [(t["ansible.builtin.systemd"]["name"], t.get("when")) for t in _load("roles/vnc/tasks/service_state.yml")]
    websockify, on = "{{ websockify_service_name }}", "websockify_enabled | bool"
    assert steps == [
        (websockify, ["vnc_service_state == 'stopped'", on]),
        ("{{ vnc_service_name }}", None),
        (websockify, ["vnc_service_state == 'started'", on]),
    ]


def test_the_registration_names_the_port_the_desktop_listens_on() -> None:
    """Left out, the SLM stores 5900 plus the display and ignores an inventory's own base port."""
    (task,) = _load("roles/vnc/tasks/register-credentials.yml")
    port = task["vars"]["node_credentials_body"]["vnc_port"]
    assert _render(port, vnc_rfb_port="6001") == "6001"


def test_a_bootstrap_without_an_inventory_loads_the_shared_ports_first() -> None:
    (play,) = _load("playbooks/bootstrap-node.yml")
    names = [task["name"] for task in play["tasks"]]
    load = names.index("Load the shared settings when the inventory has none")
    assert load < names.index("Allow the VNC ports on a vnc node")
    assert play["tasks"][load]["when"] == "vnc_rfb_base_port is not defined"
    assert play["tasks"][load]["ansible.builtin.include_vars"]["file"].endswith("/inventory/group_vars/all.yml")


def test_the_browser_desktop_listens_on_the_port_its_firewall_rule_opens() -> None:
    unit = (_ANSIBLE / "roles/browser/templates/vnc.service.j2").read_text(encoding="utf-8")
    assert "-rfbport {{ vnc_rfb_port }} " in unit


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


_NAMED = re.compile(r"(?<![\w.])vnc_port(?!\w)")
_REGISTRATION = "roles/vnc/tasks/register-credentials.yml"
# The SLM's API calls the field `vnc_port`, so the body the role sends has it once, with the role's own port as value.
_API_FIELD = re.compile(
    r'^( +node_credentials_body:\n(?: {6}.*\n)*?) {6}vnc_port: "\{\{ vnc_rfb_port \| int \}\}"$', re.MULTILINE
)


def _vnc_port_names(rel: str, text: str) -> list[str]:
    return _NAMED.findall(_API_FIELD.sub(r"\1", text, count=1) if rel == _REGISTRATION else text)


def test_one_name_no_longer_means_three_ports() -> None:
    files = [p for p in _ANSIBLE.rglob("*") if p.is_file() and p.suffix in {".yml", ".j2"}]
    assert len(files) > 100, "the scan does not reach the playbooks"
    texts = {p.relative_to(_ANSIBLE).as_posix(): p.read_text(encoding="utf-8") for p in files}
    assert [rel for rel, text in texts.items() if _vnc_port_names(rel, text)] == []


_FIELD = '      vnc_port: "{{ vnc_rfb_port | int }}"\n'
_BODY = "  vars:\n    node_credentials_body:\n      port: 1\n"


@pytest.mark.parametrize(
    ("rel", "text", "refused"),
    [
        (_REGISTRATION, _BODY + _FIELD, 0),
        ("roles/vnc/tasks/verify.yml", _BODY + _FIELD, 1),
        (_REGISTRATION, _BODY + _FIELD + _FIELD, 1),
        (_REGISTRATION, _BODY + _FIELD + '      port: "{{ vnc_port }}"\n', 1),
        (_REGISTRATION, "  vars:\n" + _FIELD, 1),
        (_REGISTRATION, _BODY + "    node_credentials_kind: VNC\n" + _FIELD, 1),
        (_REGISTRATION, _BODY + '      vnc_port: "{{ websockify_port | int }}"\n', 1),
        (_REGISTRATION, _BODY + '      vnc_port: "{{ vnc_rfb_port | default(vnc_port) }}"\n', 2),
    ],
)
def test_only_the_field_of_the_api_body_may_have_that_name(rel: str, text: str, refused: int) -> None:
    assert len(_vnc_port_names(rel, text)) == refused
