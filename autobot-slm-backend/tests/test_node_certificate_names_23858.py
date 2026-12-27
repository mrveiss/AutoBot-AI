# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A certificate names the node it is for, and monitoring checks it (#23858)."""

import re
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_NAMES = _ANSIBLE / "_shared/tasks/node_cert_names.yml"


def _render(**host) -> str:
    """``autobot_node_cert_san`` for a node with these inventory values and facts."""
    env = Environment(autoescape=False)  # noqa: S701 - renders a certificate extension, not HTML
    env.filters["regex_replace"] = lambda value, pattern, new: re.sub(pattern, new, value)
    env.filters["extract"] = lambda key, table, name: table[key].get(name, env.undefined())
    env.tests["match"] = lambda value, pattern: bool(re.match(pattern, value))
    env.tests["search"] = lambda value, pattern: bool(re.search(pattern, value))
    env.filters["regex_findall"] = lambda value, pattern: re.findall(pattern, value)
    env.filters["bool"] = bool
    _, collect, write = yaml.safe_load(_NAMES.read_text(encoding="utf-8"))
    names = env.compile_expression(
        collect["ansible.builtin.set_fact"]["autobot_node_cert_names"].strip().removeprefix("{{").removesuffix("}}")
    )(**{"ansible_facts": {}, **host})
    template = env.from_string(write["ansible.builtin.set_fact"]["autobot_node_cert_san"])
    return template.render(autobot_node_cert_names=names, **write["vars"])


def test_a_node_is_named_by_what_others_use_to_reach_it() -> None:
    facts = {"hostname": "box", "fqdn": "box.lan", "default_ipv4": {"address": "192.0.2.7"}}
    san = _render(inventory_hostname="02-Frontend", ansible_host="192.0.2.8", ansible_facts=facts).split(",")
    assert set(san) == {
        "IP:192.0.2.8",
        "IP:192.0.2.7",
        "IP:127.0.0.1",
        "DNS:02-Frontend",
        "DNS:02-Frontend.autobot.internal",
        "DNS:box",
        "DNS:box.lan",
        "DNS:localhost",
    }


def test_a_play_that_gathers_no_facts_reads_them_first() -> None:
    first = yaml.safe_load(_NAMES.read_text(encoding="utf-8"))[0]
    assert first["ansible.builtin.setup"] == {"gather_subset": ["!all", "network"]}
    missing = "ansible_facts['default_ipv4'] is not defined or ansible_facts['fqdn'] is not defined"
    assert missing in first["when"], "the certificate carries both"


@pytest.mark.parametrize("subject", [{"_cert_subject": "/CN=autobot-slm/O=AutoBot"}, {"node_cn": "autobot-slm"}])
def test_the_common_name_is_one_of_the_names(subject) -> None:
    assert "DNS:autobot-slm" in _render(inventory_hostname="node1", **subject).split(",")


def test_a_certificate_of_the_fleet_ca_takes_no_name_from_the_node() -> None:
    facts = {"hostname": "02-backend", "fqdn": "slm.lan", "default_ipv4": {"address": "192.0.2.9"}}
    san = _render(inventory_hostname="node1", ansible_facts=facts, node_cert_names_trust_facts=False)
    assert san == "IP:127.0.0.1,DNS:node1,DNS:node1.autobot.internal,DNS:localhost"
    for path, slm_only in {
        "playbooks/setup-internal-ca.yml": "inventory_hostname == slm_manager_inventory_host",
        "_shared/tasks/replace_node_cert.yml": "slm_manager_inventory_host in node_cert_names_rows",
    }.items():
        text = (_ANSIBLE / path).read_text(encoding="utf-8")
        assert f'node_cert_names_trust_facts: "{{{{ {slm_only} }}}}"' in text


def test_a_machine_with_two_inventory_names_carries_both() -> None:
    hostvars = {"slm": {"ansible_host": "192.0.2.1"}, "ui": {}}
    san = _render(inventory_hostname="slm", hostvars=hostvars, node_cert_names_rows=["slm", "ui"]).split(",")
    assert {"DNS:slm", "DNS:ui", "DNS:slm.autobot.internal", "DNS:ui.autobot.internal", "IP:192.0.2.1"} <= set(san)


def test_a_node_without_facts_still_gets_its_names() -> None:
    san = _render(inventory_hostname="node1").split(",")
    assert san == ["IP:127.0.0.1", "DNS:node1", "DNS:node1.autobot.internal", "DNS:localhost"]


@pytest.mark.parametrize("address", ["192.0.2.8", "2001:db8::8"])
def test_an_address_as_inventory_name_is_an_address(address) -> None:
    san = _render(inventory_hostname=address, ansible_host=address).split(",")
    assert san.count(f"IP:{address}") == 1 and f"DNS:{address}" not in san
    assert not [name for name in san if name.startswith("DNS:") and ":" in name.removeprefix("DNS:")]


def test_a_value_that_is_no_name_cannot_add_to_the_certificate() -> None:
    san = _render(inventory_hostname="node1", ansible_host="x,DNS:bank.example")
    assert "bank.example" not in san


def _commands(path: Path) -> list[str]:
    """Every ``openssl`` command that creates a certificate in *path*."""
    text = path.read_text(encoding="utf-8")
    documents = yaml.safe_load(text)
    tasks = [task for entry in documents for task in entry.get("tasks", [entry])]
    commands = [str((task.get("ansible.builtin.command") or {}).get("cmd", "")) for task in tasks]
    return [command for command in commands if re.search(r"openssl (req -x509|x509 -req)", command)]


def test_every_command_that_creates_a_node_certificate_gives_it_the_names() -> None:
    (generated,) = _commands(_ANSIBLE / "_shared/tasks/generate_self_signed_cert.yml")
    assert "-addext 'subjectAltName={{ autobot_node_cert_san }}'" in generated
    (vnc,) = _commands(_ANSIBLE / "roles/vnc/tasks/main.yml")
    assert "-addext 'subjectAltName={{ autobot_node_cert_san }}'" in vnc
    playbook = _ANSIBLE / "playbooks/setup-internal-ca.yml"
    (ca,) = _commands(_ANSIBLE / "_shared/tasks/ensure_fleet_ca.yml")
    (signed,) = _commands(playbook)
    assert "CN=AutoBot-CA" in ca, "the CA's own certificate names no host"
    assert "-addext 'keyUsage = critical, keyCertSign, cRLSign'" in ca, "a strict client refuses a CA without it"
    assert "-extfile /tmp/ansible-sign-{{ inventory_hostname }}.ext" in signed
    assert "subjectAltName = {{ autobot_node_cert_san }}" in playbook.read_text(encoding="utf-8")


#: Template -> lines that switch certificate verification off. #23858 removes the last one, together with the
#: step that puts the fleet CA on every node; without that CA Prometheus could not check the backend at all.
_UNVERIFIED = {"prometheus.yml.j2": 1}
_OFF = re.compile(
    r"(?i)^[^#]*(?:insecure_?skip_?verify|tls_?skip_?verify(?:_insecure)?)\W*[:=]\s*[\"']?(?:true|yes|on|1)\b"
)


def _unverified(text: str) -> int:
    return sum(bool(_OFF.search(line)) for line in text.splitlines())


def test_no_monitoring_template_switches_verification_off() -> None:
    templates = sorted((_ANSIBLE / "roles/monitoring/templates").glob("*.j2"))
    assert {"prometheus.yml.j2", "alertmanager.yml.j2", "grafana-datasource.yml.j2"} <= {t.name for t in templates}
    found = {t.name: _unverified(t.read_text(encoding="utf-8")) for t in templates}
    assert {name: count for name, count in found.items() if count} == _UNVERIFIED


@pytest.mark.parametrize(
    ("line", "off"),
    [
        ("      insecure_skip_verify: true", True),
        ("tls_config: {insecure_skip_verify: 'yes'}", True),
        ("      tlsSkipVerify: true", True),
        ("tls_skip_verify_insecure = true", True),
        ("      insecure_skip_verify: false", False),
        ("      # insecure_skip_verify: true", False),
        ("      ca_file: /etc/prometheus/backend-ca.pem", False),
    ],
)
def test_the_pattern_tells_off_from_on(line, off) -> None:
    assert bool(_unverified(line)) is off
