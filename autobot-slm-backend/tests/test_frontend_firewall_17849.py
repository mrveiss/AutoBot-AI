# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A firewall rule does what its label says, and the development port is not open to everyone (#17849)."""

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_PORTS = {
    name: value
    for source in ("inventory/group_vars/all.yml", "roles/frontend/defaults/main.yml")
    for name, value in yaml.safe_load((_ANSIBLE / source).read_text(encoding="utf-8")).items()
}
_DEV_PORT = str(_PORTS["frontend_port"])
_DEV_KINDS = ("development-services", "hybrid-docker")


class _Loader(yaml.SafeLoader):
    """Reads Ansible's own tags (``!unsafe``, ``!vault``) as nothing."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


_MODULES = ("ufw", "community.general.ufw")


def _mappings(node):
    """Every mapping in *node*, without the arguments of the firewall module: those belong to their task."""
    if isinstance(node, dict):
        yield node
        node = [value for key, value in node.items() if key not in _MODULES]
    for child in node if isinstance(node, list) else []:
        yield from _mappings(child)


def _port(value) -> str:
    """A port, with a shared or frontend variable replaced by its value."""
    name = re.fullmatch(r"(?:\{\{ )?(\w+)(?: \}\})?", str(value))
    return str(_PORTS.get(name.group(1), value)) if name else str(value)


def _by_rule(task: dict, rule: dict) -> list[tuple[str, str, str]]:
    """What one firewall task opens; a rule per item when it loops over a list or over one in its ``vars``."""
    label, source = str(rule.get("comment") or task.get("name")), str(rule.get("from_ip", "any"))
    if "item" not in str(rule["port"]):
        return [(label, _port(rule["port"]), source)]
    if isinstance(task.get("loop"), list):
        return [(label, _port(port), source) for port in task["loop"]]
    items = [item for item in _mappings(task.get("vars")) if "port" in item]
    return [(str(item.get("name")), _port(item["port"]), str(item.get("src", "any"))) for item in items]


def _opened(document) -> list[tuple[str, str, str]]:
    """``(label, port, source)`` for every port that a firewall task or a list of rules opens."""
    found = []
    for item in _mappings(document):
        rule = next((item[name] for name in _MODULES if name in item), None)
        if isinstance(rule, dict) and rule.get("delete"):
            continue  # closes a port
        if isinstance(rule, dict) and "port" in rule:
            found += _by_rule(item, rule)
        elif isinstance(item.get("ports"), list) and "services" in item:  # enroll-node.yml, one entry per role
            found += [(str(item["services"]), _port(port), "any") for port in item["ports"]]
        elif item.get("rule") == "allow" and "port" in item:  # the lists in group_vars
            found.append((str(item.get("comment")), _port(item["port"]), str(item.get("src", "any"))))
    return found


def _all() -> dict[str, list]:
    files = [*_ANSIBLE.glob("playbooks/*.yml"), *_ANSIBLE.glob("roles/*/tasks/*.yml")]
    files += [*_ANSIBLE.glob("inventory/group_vars/*.yml"), *_ANSIBLE.glob("*.yml")]
    read = {path: list(yaml.load_all(path.read_text(encoding="utf-8"), _Loader)) for path in files}  # nosec B506
    return {str(path.relative_to(_ANSIBLE)): _opened(documents) for path, documents in read.items()}


def test_the_development_port_is_open_to_the_internal_network_only() -> None:
    rules = [(name, *rule) for name, opened in _all().items() for rule in opened if rule[1] == _DEV_PORT]
    assert {Path(rule[0]).name for rule in rules} == {
        "deploy-development-services.yml",
        "deploy-hybrid-docker.yml",
        "frontend.yml",
    }
    assert [rule for rule in rules if "network_subnet" not in rule[3]] == []


def test_the_old_open_rule_is_deleted_wherever_a_frontend_is_set_up() -> None:
    """A rule for the internal network does not replace the one for everyone on a machine that has it."""
    (task,) = yaml.safe_load((_ANSIBLE / "roles/frontend/tasks/close_dev_port.yml").read_text(encoding="utf-8"))
    rule = task["community.general.ufw"]
    assert (rule["rule"], rule["proto"], rule["delete"]) == ("allow", "tcp", True)
    assert _port(str(rule["port"]).replace(" | string", "")) == _DEV_PORT
    assert not {"from_ip", "from", "src"} & set(rule), "the old rule has no source"
    for name in ("roles/frontend/tasks/main.yml", *(f"playbooks/deploy-{kind}.yml" for kind in _DEV_KINDS)):
        source = (_ANSIBLE / name).read_text(encoding="utf-8")
        assert "close_dev_port.yml" in str(yaml.load(source, _Loader))  # nosec B506


def test_a_rule_that_says_https_opens_443() -> None:
    rules = [rule for opened in _all().values() for rule in opened if re.match(r"(Nginx )?HTTPS\b", rule[0])]
    assert len(rules) >= 4, "the walk lost the rules it is about"
    assert [rule for rule in rules if rule[1] != "443"] == []


def test_the_port_is_defined_in_one_place_of_the_role() -> None:
    assert (_PORTS["frontend_port"], _PORTS["frontend_tls_port"]) == (5173, 443)
    outranking = yaml.safe_load((_ANSIBLE / "roles/frontend/vars/main.yml").read_text(encoding="utf-8")) or {}
    assert not {"frontend_port", "frontend_tls_port"} & set(outranking)


def test_the_walk_sees_the_rules_that_were_wrong() -> None:
    looped = {"name": "Allow", "ufw": {"port": "{{ item }}"}, "loop": ["443", "5173"]}
    mislabelled = {"ufw": {"port": "{{ frontend_port }}", "comment": "HTTPS"}}
    enrolled = {"services": ["nginx"], "ports": [5173, 80]}
    assert _opened([looped]) == [("Allow", "443", "any"), ("Allow", "5173", "any")]
    assert _opened([mislabelled]) == [("HTTPS", "5173", "any")]
    assert _opened([enrolled])[0][1:] == ("5173", "any")
