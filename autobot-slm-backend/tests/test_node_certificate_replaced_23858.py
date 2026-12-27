# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An update gives a node a certificate from the fleet CA, for the key it has (#23858)."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import ChainableUndefined, Environment

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_SCRIPT = _ANSIBLE / "_shared/files/node_cert.sh"
_SAN = "DNS:node1,IP:192.0.2.8,DNS:localhost"
_OWN = "/C=US/ST=State/L=City/O=AutoBot/CN=node1.autobot.internal"

_ELSEWHERE = "skip it was made neither by AutoBot nor by this fleet's CA"

#: Stands in for nginx: the n-th configuration check fails when FAIL_AT is n.
_NGINX = """#!/bin/bash
n=$(($(cat "$LOG" 2>/dev/null || echo 0) + 1)); echo "$n" >"$LOG"; [ "$n" != "${FAIL_AT:-0}" ]
"""


def _openssl(*args) -> str:
    return subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True, encoding="utf-8").stdout


def _self_signed(folder: Path, name: str, subject: str) -> None:
    folder.mkdir(exist_ok=True)
    key, cert = folder / f"{name}-key.pem", folder / f"{name}-cert.pem"
    _openssl(
        "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", 90, "-subj", subject, "-keyout", key, "-out", cert
    )


class _Node:
    """A node's certificate folder, the CA's folder, and the script run against them."""

    def __init__(self, root: Path, subject: str = _OWN) -> None:
        self.certs, self.ca, tools = root / "certs", root / "ca", root / "bin"
        _self_signed(self.certs, "server", subject)
        _self_signed(self.ca, "ca", "/CN=AutoBot-CA/O=AutoBot")
        tools.mkdir()
        for tool, text in {"nginx": _NGINX, "systemctl": "#!/bin/bash\nexit 0\n"}.items():
            (tools / tool).write_text(text, encoding="utf-8")
            (tools / tool).chmod(0o755)
        self.env = {
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(root / "nginx-checks"),
            "NODE_CERT_DIR": str(self.certs),
            "NODE_CERT_CA_DIR": str(self.ca),
            "NODE_CERT_CA": (self.ca / "ca-cert.pem").read_text(encoding="utf-8"),
            "NODE_CERT_SAN": _SAN,
            "NODE_CERT_CN": "autobot-node1",
        }

    def run(self, step: str, **env) -> tuple[int, str]:
        done = subprocess.run(
            ["bash", str(_SCRIPT), step], env={**self.env, **env}, capture_output=True, encoding="utf-8", check=False
        )
        return done.returncode, done.stdout.strip()

    def replace(self, **env) -> tuple[int, str]:
        _, request = self.run("request")
        _, signed = self.run("sign", NODE_CERT_CSR=request)
        return self.run("install", NODE_CERT_NEW=signed, **env)

    def text(self, name: str = "server-cert.pem") -> str:
        return (self.certs / name).read_text(encoding="utf-8")

    def copies(self) -> list[str]:
        return [path.read_text(encoding="utf-8") for path in self.certs.glob("server-cert.pem.*")]


def test_the_new_one_verifies_and_the_key_and_the_old_one_are_kept(tmp_path) -> None:
    node = _Node(tmp_path)
    old, key = node.text(), node.text("server-key.pem")
    assert node.run("state") == (0, "replace it is signed by the node itself")
    code, answer = node.replace()
    assert (code, answer.startswith("replaced; the old certificate is kept as server-cert.pem.")) == (0, True)
    for check in (("-verify_ip", "192.0.2.8"), ("-verify_hostname", "node1")):
        _openssl("verify", *check, "-CAfile", node.ca / "ca-cert.pem", node.certs / "server-cert.pem")
    assert node.text("server-key.pem") == key
    assert node.copies() == [old]
    assert node.run("state") == (0, "keep")


def test_the_old_one_is_back_when_nginx_refuses_the_new_one(tmp_path) -> None:
    node = _Node(tmp_path)
    old = node.text()
    for _ in range(2):
        (tmp_path / "nginx-checks").unlink(missing_ok=True)
        assert node.replace(FAIL_AT="2") == (
            1,
            "failed: nginx did not take the new certificate; the old one is back in place",
        )
    assert node.text() == old
    assert node.copies() == [old], "one copy, however often it fails"


def test_nothing_changes_when_nginx_was_already_broken(tmp_path) -> None:
    node = _Node(tmp_path)
    old = node.text()
    assert node.replace(FAIL_AT="1")[0] == 1
    assert node.text() == old and node.copies() == []


def test_a_certificate_that_does_not_fit_is_not_put_in_place(tmp_path) -> None:
    node = _Node(tmp_path)
    old = node.text()
    _, signed = node.run("sign", NODE_CERT_CSR=node.run("request")[1], NODE_CERT_SAN="DNS:other")
    assert node.run("install", NODE_CERT_NEW=signed) == (
        1,
        "failed: the new certificate does not carry DNS:node1",
    )
    assert node.run("install", NODE_CERT_NEW=node.env["NODE_CERT_CA"])[0] == 1, "another key"
    assert node.run("install", NODE_CERT_NEW=old)[0] == 1, "not from the fleet CA"
    assert node.run("install", NODE_CERT_NEW="")[0] == 1
    assert node.text() == old and node.copies() == []


def test_a_certificate_from_elsewhere_is_left_alone(tmp_path) -> None:
    node = _Node(tmp_path, subject="/O=Company/CN=node1")
    assert node.run("state") == (0, _ELSEWHERE)
    assert node.run("state", NODE_CERT_DIR=str(tmp_path / "none"))[1].startswith("skip no certificate")


def test_a_certificate_the_machine_itself_trusts_is_left_alone(tmp_path) -> None:
    node, company = _Node(tmp_path), tmp_path / "company"
    _self_signed(company, "root", "/O=Company/CN=Company Root")
    request = tmp_path / "request.pem"
    _openssl("req", "-new", "-key", node.certs / "server-key.pem", "-subj", "/CN=www.company.example", "-out", request)
    issue = ["x509", "-req", "-in", request, "-days", 90, "-set_serial", 1, "-out", node.certs / "server-cert.pem"]
    _openssl(*issue, "-CA", company / "root-cert.pem", "-CAkey", company / "root-key.pem")
    trusted = {"SSL_CERT_FILE": str(company / "root-cert.pem")}
    assert node.run("state", **trusted) == (0, _ELSEWHERE)


def test_a_node_cannot_ask_for_another_subject(tmp_path) -> None:
    node = _Node(tmp_path)
    _, request = node.run("request", NODE_CERT_CN="autobot-node2")
    assert node.run("sign", NODE_CERT_CSR=request) == (1, "failed: the request is for another subject")
    assert node.run("sign", NODE_CERT_CSR="nothing") == (1, "failed: unusable request")


def test_a_node_that_trusts_another_ca_is_left_alone(tmp_path) -> None:
    node = _Node(tmp_path)
    (node.certs / "ca-cert.pem").write_text(node.text(), encoding="utf-8")
    assert node.run("state") == (0, "skip this node trusts another CA")


def test_a_new_name_replaces_it_again(tmp_path) -> None:
    node = _Node(tmp_path)
    assert node.replace()[0] == 0
    assert node.run("state", NODE_CERT_SAN=f"{_SAN},DNS:node9") == (0, "replace it does not carry DNS:node9")


@pytest.mark.parametrize("names", ["", "DNS:a\nbasicConstraints=CA:TRUE", "email:a", "DNS:a,,DNS:b"])
def test_names_that_are_not_names_are_not_signed(tmp_path, names) -> None:
    node = _Node(tmp_path)
    assert node.run("sign", NODE_CERT_CSR=node.run("request")[1], NODE_CERT_SAN=names) == (1, "failed: unusable names")


def _certificate_play() -> dict:
    plays = yaml.safe_load((_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8"))
    (play,) = [play for play in plays if "/replace_node_cert.yml" in str(play)]
    return play


def _rows(host: str, inventory: dict[str, dict]) -> list[str]:
    """The inventory names that share *host*'s certificate, as the update works them out."""
    env = Environment(autoescape=False, undefined=ChainableUndefined)  # noqa: S701 - an Ansible expression, not HTML
    env.filters["extract"] = lambda key, table: table[key]
    assert _certificate_play()["tasks"][0]["ansible.builtin.import_tasks"] == "../_shared/tasks/node_cert_rows.yml"
    (task,) = yaml.safe_load((_ANSIBLE / "_shared/tasks/node_cert_rows.yml").read_text(encoding="utf-8"))
    find = task["ansible.builtin.set_fact"]["node_cert_names_rows"]
    hostvars = {name: {"inventory_hostname": name, **values} for name, values in inventory.items()}
    groups = {"slm_server": ["slm"], "infrastructure": [*inventory]}
    expression = env.compile_expression(find.strip().removeprefix("{{").removesuffix("}}"))
    return expression(**hostvars[host], hostvars=hostvars, groups=groups)


def test_two_rows_on_one_machine_share_one_certificate() -> None:
    inventory = {
        "slm": {"ansible_host": "192.0.2.1", "ansible_connection": "local"},
        "ui": {"ansible_host": "192.0.2.1", "ansible_connection": "local"},
        "loop": {"ansible_host": "127.0.0.1", "ansible_connection": "local"},
        "db": {"ansible_host": "192.0.2.2"},
        "cache": {"ansible_host": "192.0.2.2"},
        "npu": {"ansible_host": "192.0.2.3"},
    }
    assert _rows("ui", inventory) == _rows("slm", inventory) == _rows("loop", inventory) == ["loop", "slm", "ui"]
    assert _rows("db", inventory) == _rows("cache", inventory) == ["cache", "db"]
    assert _rows("npu", inventory) == ["npu"]


def _makes_a_new_one(exists: bool, expiring: bool, names: list[str] | None) -> bool:
    """Whether the step that makes sure there is a certificate writes a self-signed one."""
    env = Environment(autoescape=False)  # noqa: S701 - an Ansible expression, not HTML
    env.filters["regex_replace"] = lambda value, pattern, new: re.sub(pattern, new, value)
    tasks = yaml.safe_load((_ANSIBLE / "_shared/tasks/ensure_node_tls_cert.yml").read_text(encoding="utf-8"))
    (decide,) = [t for t in tasks if "autobot_node_cert_make" in t.get("ansible.builtin.set_fact", {})]
    acting = [t for t in tasks if t.get("when") == "autobot_node_cert_make | bool"]
    assert ["cp -p" in str(t) for t in acting] == [True, False, False], "a copy, then a new one, then the note of it"
    expression = decide["ansible.builtin.set_fact"]["autobot_node_cert_make"].strip()
    return env.compile_expression(expression.removeprefix("{{").removesuffix("}}"))(
        autobot_node_cert_stat={"stat": {"exists": exists}},
        autobot_node_cert_valid={"rc": int(expiring)} if exists else {},
        autobot_node_cert_names_read={"rc": int(names is None), "stdout_lines": names or []} if exists else {},
    )


def test_only_one_that_autobot_signed_itself_is_made_again() -> None:
    """Were it, a failure before the step above would leave a node that the others refuse."""
    own = ["subject=CN=a,O=AutoBot,C=US", "issuer=CN=a,O=AutoBot,C=US"]
    for other in (
        ["subject=CN=a,O=AutoBot", "issuer=CN=AutoBot-CA,O=AutoBot"],
        ["subject=O=Company", "issuer=O=Company"],
    ):
        assert not _makes_a_new_one(exists=True, expiring=True, names=other)
    assert _makes_a_new_one(exists=True, expiring=True, names=own)
    assert not _makes_a_new_one(exists=True, expiring=False, names=own)
    assert _makes_a_new_one(exists=False, expiring=False, names=None)
    assert _makes_a_new_one(exists=True, expiring=True, names=None), "one that cannot be read"


def test_a_role_restarts_its_service_only_for_a_new_one() -> None:
    flags = [
        line.strip()
        for path in _ANSIBLE.glob("roles/*/tasks/*.yml")
        for line in path.read_text(encoding="utf-8").splitlines()
        if "_cert_rotated: " in line
    ]
    assert len(flags) == 3
    assert all(flag.endswith('"{{ autobot_node_cert_make | bool }}"') for flag in flags)


def test_the_update_does_it_and_cannot_fail_on_it() -> None:
    play = _certificate_play()
    assert set(play["hosts"].split(":")) == {"slm_server", "infrastructure", "database"}
    others = {p.name for p in _ANSIBLE.rglob("*.yml") if "/replace_node_cert.yml" in p.read_text(encoding="utf-8")}
    assert others == {"update-all-nodes.yml", "provision-fleet-roles.yml"}
    provision = yaml.safe_load((_ANSIBLE / "playbooks/provision-fleet-roles.yml").read_text(encoding="utf-8"))
    (sign,) = [task for play in provision for task in play.get("tasks") or [] if "/replace_node_cert.yml" in str(task)]
    assert sign["when"] == "autobot_node_cert_created | default(false) | bool", "only the update replaces an old one"
    (phase,) = [play for play in provision if sign in (play.get("tasks") or [])]
    assert phase["tags"] == ["always"], "a run for one role can make a certificate as well"
    (step,) = yaml.safe_load((_ANSIBLE / "_shared/tasks/replace_node_cert.yml").read_text(encoding="utf-8"))
    assert "when" not in step, "a condition here would also decide the steps that run once for all nodes"
    assert "NOT REPLACED, the old certificate stays in use" in str(step["rescue"])
    assert "server-key" not in str(step) and "ca-key" not in str(step), "no private key is read or sent"
    summary = (_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8")
    assert "map('extract', hostvars, 'node_cert_report')" in summary, "the summary says what happened"
