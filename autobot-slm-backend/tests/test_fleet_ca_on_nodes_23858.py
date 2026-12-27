# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The fleet CA goes on a node only when every node has a certificate from it (#23858)."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_SCRIPT = _ANSIBLE / "_shared/files/node_cert.sh"
_TASKS = _ANSIBLE / "_shared/tasks/place_fleet_ca.yml"


def _openssl(*args) -> None:
    subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)


def _authority(folder: Path) -> Path:
    folder.mkdir()
    key, cert = folder / "ca-key.pem", folder / "ca-cert.pem"
    _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=AutoBot-CA", "-keyout", key, "-out", cert)
    return folder


def _certificate(folder: Path, authority: Path, days: int = 90, names: str = "") -> str:
    """A node's certificate folder with a certificate from *authority*; returns the certificate."""
    folder.mkdir(exist_ok=True)
    key, cert, request = folder / "server-key.pem", folder / "server-cert.pem", folder / "request.pem"
    _openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=n", "-keyout", key, "-out", request)
    issue = ("x509", "-req", "-in", request, "-days", days, "-set_serial", 1, "-out", cert)
    if names:
        (folder / "names").write_text(names, encoding="utf-8")
        issue += ("-extfile", folder / "names")
    _openssl(*issue, "-CA", authority / "ca-cert.pem", "-CAkey", authority / "ca-key.pem")
    return cert.read_text(encoding="utf-8")


def _run(step: str, **env) -> str:
    done = subprocess.run(["bash", str(_SCRIPT), step], env=_path() | env, capture_output=True, encoding="utf-8")
    return done.stdout.strip()


def _path() -> dict[str, str]:
    return {"PATH": "/usr/local/bin:/usr/bin:/bin"}


@pytest.fixture()
def ca(tmp_path) -> Path:
    return _authority(tmp_path / "ca")


def _record(ca: Path, rows: str, certificate: str) -> None:
    assert _run("record", NODE_CERT_CA_DIR=str(ca), NODE_CERT_ROWS=rows, NODE_CERT_NEW=certificate) == ""


def _waiting(ca: Path, rows: str) -> str:
    return _run("waiting", NODE_CERT_CA_DIR=str(ca), NODE_CERT_ROWS=rows)


def test_it_waits_for_every_node_and_names_the_missing_ones(tmp_path, ca) -> None:
    _record(ca, "slm,ui", _certificate(tmp_path / "slm", ca))
    assert _waiting(ca, "slm,ui,db,new") == "waiting for db (not updated yet), new (not updated yet)"
    _record(ca, "db", _certificate(tmp_path / "db", _authority(tmp_path / "other")))
    assert _waiting(ca, "slm,ui,db") == "waiting for db (its certificate is not from the fleet CA)"
    _record(ca, "db", _certificate(tmp_path / "db", ca))
    _record(ca, "new", "")
    assert _waiting(ca, "slm,ui,db,new") == "ready", "a node without a certificate serves nothing to verify"


def test_an_expired_certificate_holds_it_up(tmp_path, ca) -> None:
    _record(ca, "db", _certificate(tmp_path / "db", ca, days=0))
    assert _waiting(ca, "db") == "waiting for db (its certificate has expired)"


def test_nobody_gets_a_ca_that_has_expired(tmp_path, ca) -> None:
    """A node that has it would refuse every other node, whatever their certificates say."""
    _record(ca, "db", _certificate(tmp_path / "db", ca))
    assert _waiting(ca, "db") == "ready"
    cert, expired = ca / "ca-cert.pem", tmp_path / "expired.pem"
    _openssl("x509", "-in", cert, "-signkey", ca / "ca-key.pem", "-days", 0, "-out", expired)
    expired.replace(cert)
    assert _waiting(ca, "db") == "waiting for a fleet CA that is valid at this time"


def test_the_folder_of_the_ca_is_one_setting() -> None:
    home = 'autobot_fleet_ca_dir: "/etc/autobot/ca"'
    assert home in (_ANSIBLE / "inventory/group_vars/all.yml").read_text(encoding="utf-8")
    uses = [
        f"{path.name}: {line.strip()}"
        for path in _ANSIBLE.rglob("*.yml")
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"/etc/autobot/ca(?![\w-])", line) and not line.startswith(("#", home))
    ]
    assert len(uses) > 5, "found nothing to check"
    assert [use for use in uses if "autobot_fleet_ca_dir | default('/etc/autobot/ca')" not in use] == []


def test_a_node_that_moved_to_another_address_holds_it_up(tmp_path, ca) -> None:
    names = "subjectAltName=DNS:db.lan,IP:192.0.2.8"
    _record(ca, "db", _certificate(tmp_path / "db", ca, names=names))
    for address in ("192.0.2.8", "db.lan"):
        assert _waiting(ca, f"db={address}") == "ready"
    for address in ("192.0.2.9", "new.lan"):
        assert _waiting(ca, f"db={address}") == f"waiting for db (its certificate does not carry {address})"


def test_a_node_name_with_a_space_works(tmp_path, ca) -> None:
    _record(ca, "web%20one", _certificate(tmp_path / "web", ca))
    assert _waiting(ca, "web%20one") == "ready"


@pytest.mark.parametrize("rows", ["", "../db", "a,,b", "a b", "a=", "=b"])
def test_a_name_cannot_leave_the_folder(ca, rows) -> None:
    for step in ("record", "waiting"):
        answer = _run(step, NODE_CERT_CA_DIR=str(ca), NODE_CERT_ROWS=rows, NODE_CERT_NEW="x")
        assert answer == "failed: unusable node names"


def test_the_node_gets_the_ca_once(tmp_path, ca) -> None:
    node, pem = tmp_path / "node", (ca / "ca-cert.pem").read_text(encoding="utf-8")
    _certificate(node, ca)
    env = {"NODE_CERT_DIR": str(node), "NODE_CERT_CA": pem}  # Ansible passes the final newline on
    assert [_run("trust", **env), _run("trust", **env)] == ["trusted now", "trusted already"]
    assert (node / "ca-cert.pem").read_text(encoding="utf-8") == pem


def test_a_node_with_another_ca_or_certificate_does_not_get_it(tmp_path, ca) -> None:
    node, other = tmp_path / "node", _authority(tmp_path / "other")
    _certificate(node, other)
    env = {"NODE_CERT_DIR": str(node), "NODE_CERT_CA": (ca / "ca-cert.pem").read_text(encoding="utf-8")}
    assert _run("trust", **env) == "skip this node's own certificate is not from the fleet CA"
    assert not (node / "ca-cert.pem").exists()
    theirs = (other / "ca-cert.pem").read_text(encoding="utf-8")
    (node / "ca-cert.pem").write_text(theirs, encoding="utf-8")
    assert _run("trust", **env) == "skip this node trusts another CA"
    assert (node / "ca-cert.pem").read_text(encoding="utf-8") == theirs


def test_the_step_places_it_only_when_all_are_ready_and_never_fails_the_run() -> None:
    (step,) = yaml.safe_load(_TASKS.read_text(encoding="utf-8"))
    assert "when" not in step and step["rescue"], "a condition here would hide the record as well"
    (trust,) = [task for task in step["block"] if "node_cert.sh trust" in str(task)]
    assert trust["when"] == "fleet_ca_waiting == 'ready'"
    (record,) = [task for task in step["block"] if "node_cert.sh record" in str(task)]
    assert "when" not in record


def _uses(playbook: str) -> dict:
    plays = yaml.safe_load((_ANSIBLE / "playbooks" / playbook).read_text(encoding="utf-8"))
    (task,) = [task for play in plays for task in play.get("tasks") or [] if "/place_fleet_ca.yml" in str(task)]
    return task


def test_the_update_asks_about_the_whole_fleet() -> None:
    rows = _uses("update-all-nodes.yml")["vars"]["fleet_ca_rows"]
    assert all(group in rows for group in ("slm_server", "infrastructure", "database"))


@pytest.mark.parametrize("playbook", ["provision-fleet-roles.yml", "deploy-slm-manager.yml"])
def test_an_install_only_records_it(playbook) -> None:
    """Its inventory does not list the other nodes, so it cannot tell whether they are ready."""
    assert _uses(playbook)["vars"]["fleet_ca_rows"] == []


@pytest.mark.parametrize("task_file", ["main.yml", "env_only.yml"])
def test_the_backend_env_is_written_after_a_look_for_the_ca(task_file) -> None:
    tasks = (_ANSIBLE / "roles/backend/tasks" / task_file).read_text(encoding="utf-8")
    assert 0 < tasks.find("_shared/tasks/stat_tls_certs.yml\n    apply:") < tasks.index("src: backend.env.j2")
