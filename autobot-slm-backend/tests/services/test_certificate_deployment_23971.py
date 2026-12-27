# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A certificate deployed from the TLS page reaches the node, or the answer says why not (#23971)."""

import asyncio
import subprocess
from pathlib import Path

import yaml

from services.certificate_deployment import deploy_certificate
from services.code_tree_lock import TREE_BUSY_EXIT

_BACKEND = Path(__file__).resolve().parents[2]
_ANSIBLE = _BACKEND / "ansible"
_SCRIPT = _ANSIBLE / "_shared/files/node_cert.sh"
#: The names TLSCredentialService.get_certificates returns.
_STORED = {"ca_cert": "the ca", "server_cert": "the certificate", "server_key": "the key"}


def _contents(files: dict[str, str]) -> dict[str, str]:
    return {name: Path(path).read_text(encoding="utf-8") for name, path in files.items()}


def _deploy(result: dict, certs: dict = _STORED) -> tuple[dict, dict]:
    seen: dict = {}

    async def execute(playbook_name, limit, extra_vars, timeout_s):
        assert timeout_s > 0, "it runs inside a request"
        seen.update(playbook=playbook_name, limit=limit)
        seen.update(_contents(extra_vars))
        return result

    return asyncio.run(deploy_certificate("node-1", certs, execute)), seen


def test_the_stored_certificate_and_key_go_to_the_playbook() -> None:
    answer, seen = _deploy({"success": True, "output": ""})
    assert answer["success"] is True
    assert seen == {
        "playbook": "deploy-certificate.yml",
        "limit": ["node-1"],
        "cert_file": "the certificate",
        "key_file": "the key",
    }


def test_those_are_the_names_the_service_stores_them_under() -> None:
    stored = (_BACKEND / "services/tls_credentials.py").read_text(encoding="utf-8")
    assert all(f'"{name}": ' in stored for name in _STORED)


def test_the_run_is_for_the_node_id() -> None:
    """The inventory of a run lists the nodes by ID; another name matches no host."""
    source = (_BACKEND / "api/tls.py").read_text(encoding="utf-8")
    assert "deploy_certificate(node.node_id, certs, " in source


def test_a_run_that_was_stopped_says_so() -> None:
    answer, _ = _deploy({"success": False, "output": "", "timed_out": True})
    assert "was stopped" in answer["message"]


def test_a_run_that_waited_for_an_update_says_so() -> None:
    answer, _ = _deploy({"success": False, "output": "", "returncode": TREE_BUSY_EXIT})
    assert answer == {"success": False, "message": "Not deployed: an update is using the code; try again later"}


def test_the_answer_gives_the_reason_and_nothing_else_from_the_run() -> None:
    output = 'secret text\nfatal: [node-1]: FAILED! => {"msg": "NOT DEPLOYED: it has expired"}'
    answer, _ = _deploy({"success": False, "output": output})
    assert answer == {"success": False, "message": "Not deployed: it has expired"}
    answer, _ = _deploy({"success": False, "output": "secret text"})
    assert answer["success"] is False and "secret" not in answer["message"]


def test_an_error_is_logged_and_does_not_leave_the_function(caplog) -> None:
    answer, _ = _deploy({"success": True}, certs={"certificate": "x"})
    assert answer["success"] is False
    assert "Deploying a certificate to node-1 failed" in caplog.text


def _openssl(*args) -> None:
    subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)


def _pair(folder: Path, cert: str = "cert.pem", key: str = "key.pem", signer: Path | None = None) -> Path:
    """A certificate and key for 192.0.2.8 in *folder*: signed by itself, or by the CA in *signer*."""
    folder.mkdir()
    ca = ("-CA", signer / "cert.pem", "-CAkey", signer / "key.pem") if signer else ()
    names = ("-addext", "subjectAltName=IP:192.0.2.8")
    if not ca:
        _openssl(
            *"req -x509 -newkey rsa:2048 -nodes -subj /CN=n".split(),
            *names,
            "-keyout",
            folder / key,
            "-out",
            folder / cert,
        )
        return folder
    request, extensions = folder / "request.pem", folder / "names"
    extensions.write_text("subjectAltName=IP:192.0.2.8", encoding="utf-8")
    _openssl(*"req -new -newkey rsa:2048 -nodes -subj /CN=n".split(), "-keyout", folder / key, "-out", request)
    _openssl("x509", "-req", "-in", request, "-set_serial", 1, *ca, "-extfile", extensions, "-out", folder / cert)
    return folder


def _on_node(tmp_path: Path, node: Path, new: Path, ca: str = "", nginx: str = "exit 0") -> str:
    """Run the script with stand-ins for nginx and systemctl."""
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    for name, body in (("nginx", nginx), ("systemctl", "exit 0")):
        (tools / name).write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    env = {
        "PATH": f"{tools}:/usr/local/bin:/usr/bin:/bin",
        "NODE_CERT_DIR": str(node),
        "NODE_CERT_NEW_DIR": str(new),
        "NODE_CERT_CA": ca,
        "NODE_CERT_ADDRESS": "192.0.2.8",
    }
    done = subprocess.run(["bash", str(_SCRIPT), "deploy"], env=env, capture_output=True, encoding="utf-8")
    return done.stdout.strip()


def _in_use(node: Path) -> list[str]:
    return [(node / name).read_text(encoding="utf-8") for name in ("server-cert.pem", "server-key.pem")]


def _node(tmp_path: Path, signer: Path | None = None) -> Path:
    return _pair(tmp_path / "node", "server-cert.pem", "server-key.pem", signer)


def test_the_new_pair_is_in_use_and_the_old_one_is_kept(tmp_path) -> None:
    node, new = _node(tmp_path), _pair(tmp_path / "new")
    old = _in_use(node)
    assert _on_node(tmp_path, node, new) == "deployed"
    assert _in_use(node) == [(new / name).read_text(encoding="utf-8") for name in ("cert.pem", "key.pem")]
    copies = [next(node.glob(f"{name}.[0-9]*")) for name in ("server-cert.pem", "server-key.pem")]
    assert [copy.read_text(encoding="utf-8") for copy in copies] == old
    assert copies[1].stat().st_mode & 0o077 == 0, "the copy of the key is as private as the key"


def test_the_old_pair_comes_back_when_nginx_refuses_the_new_one(tmp_path) -> None:
    node, new = _node(tmp_path), _pair(tmp_path / "new")
    old = _in_use(node)
    refuses_new = f"! cmp -s {node}/server-cert.pem {new}/cert.pem"
    answer = _on_node(tmp_path, node, new, nginx=refuses_new)
    assert answer == "failed: nginx did not take the new certificate; the old one is back in place"
    assert _in_use(node) == old


def test_the_old_pair_comes_back_when_the_certificate_cannot_be_moved(tmp_path) -> None:
    """The key is in place by then, and a new key beside the old certificate serves nobody."""
    node, new, tools = _node(tmp_path), _pair(tmp_path / "new"), tmp_path / "tools"
    old = _in_use(node)
    tools.mkdir()
    (tools / "mv").write_text('#!/bin/bash\n[[ "$2" != */new.*/cert ]] && exec /bin/mv "$@"\n', encoding="utf-8")
    (tools / "mv").chmod(0o755)
    answer = _on_node(tmp_path, node, new)
    assert answer == "failed: the new certificate and key could not be put in place; the old one is back in place"
    assert _in_use(node) == old


def test_it_is_recorded_for_every_inventory_name_of_the_machine() -> None:
    (play,) = yaml.safe_load((_ANSIBLE / "deploy-certificate.yml").read_text(encoding="utf-8"))
    find, record = play["tasks"][-2:]
    assert find["ansible.builtin.import_tasks"] == "_shared/tasks/node_cert_rows.yml"
    assert record["ansible.builtin.include_tasks"] == "_shared/tasks/place_fleet_ca.yml"
    assert "node_cert_names_rows" not in record["vars"], "it would hide the names that were found"


def test_one_that_the_other_nodes_would_refuse_is_not_deployed(tmp_path) -> None:
    authority = _pair(tmp_path / "ca")
    ca = (authority / "cert.pem").read_text(encoding="utf-8")
    node, empty = _node(tmp_path, authority), tmp_path / "empty"
    old, new = _in_use(node), _pair(tmp_path / "new")
    for folder in (node, empty):  # one with a certificate from the CA, and a node that has none yet
        assert _on_node(tmp_path, folder, new, ca=ca).startswith("failed: it is not from the fleet CA")
    assert _in_use(node) == old and not list(empty.iterdir())
    assert _on_node(tmp_path, node, _pair(tmp_path / "signed", signer=authority), ca=ca) == "deployed"


def test_a_node_with_its_own_ca_gets_one_from_that_ca_only(tmp_path) -> None:
    fleet, company = _pair(tmp_path / "fleet"), _pair(tmp_path / "company")
    ca = (fleet / "cert.pem").read_text(encoding="utf-8")
    node = _node(tmp_path, company)
    hint = f"put that CA's certificate at {node}/ca-cert.pem on this node first."
    assert _on_node(tmp_path, node, _pair(tmp_path / "early", signer=company), ca=ca).endswith(hint)
    (node / "ca-cert.pem").write_text((company / "cert.pem").read_text(encoding="utf-8"), encoding="utf-8")
    refused = _on_node(tmp_path, node, _pair(tmp_path / "new", signer=fleet), ca=ca)
    assert refused == "failed: it is not from the CA that this node trusts"
    assert _on_node(tmp_path, node, _pair(tmp_path / "theirs", signer=company), ca=ca) == "deployed"


def test_a_lone_old_key_is_kept_and_comes_back(tmp_path) -> None:
    node, new = _node(tmp_path), _pair(tmp_path / "new")
    (node / "server-cert.pem").unlink()
    key = (node / "server-key.pem").read_text(encoding="utf-8")
    assert "back in place" in _on_node(tmp_path, node, new, nginx=f"! test -e {node}/server-cert.pem")
    assert (node / "server-key.pem").read_text(encoding="utf-8") == key
    assert not (node / "server-cert.pem").exists()


def test_a_key_that_does_not_fit_is_refused(tmp_path) -> None:
    node, new, other = _node(tmp_path), _pair(tmp_path / "new"), _pair(tmp_path / "other")
    (new / "key.pem").write_text((other / "key.pem").read_text(encoding="utf-8"), encoding="utf-8")
    assert _on_node(tmp_path, node, new) == "failed: the certificate and the key do not belong together"


def test_the_playbook_hides_the_key_and_reports_the_reason() -> None:
    (play,) = yaml.safe_load((_ANSIBLE / "deploy-certificate.yml").read_text(encoding="utf-8"))
    (block,) = [task for task in play["tasks"] if "block" in task]
    (copy,) = [task for task in block["block"] if "ansible.builtin.copy" in task]
    assert copy["no_log"] is True and copy["diff"] is False
    assert "absent" in str(block["always"]), "the key does not stay in the temporary folder"
    (fail,) = [task for task in play["tasks"] if "ansible.builtin.fail" in task]
    assert fail["ansible.builtin.fail"]["msg"].startswith("NOT DEPLOYED: ")
