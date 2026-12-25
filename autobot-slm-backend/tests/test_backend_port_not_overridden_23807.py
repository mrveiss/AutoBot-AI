# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23807: no playbook starts the backend on nginx's TLS port, and its plain port is checked on its own host.

Since #957 uvicorn serves plain HTTP on ``backend_port`` and nginx serves TLS on ``backend_nginx_port``. Plays that
set ``backend_port`` themselves kept the older value and would start uvicorn on nginx's port.
"""

import re
from pathlib import Path

import pytest
import yaml

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_ENV_VARS = "vars/backend-env.yml"
_PORT_NAMES = ("backend_port", "backend_nginx_port")
# Plays that still set a port. Neither deploys the backend; which port each should read is the open decision on
# #21400. Exact, so an entry whose play stops setting the port has to be removed here.
_STILL_SET = {("setup-browser-worker.yml", "backend_port"), ("setup-user-frontend.yml", "backend_port")}
_PLAIN_HTTP_TO_TLS = re.compile(r"http://[^\s\"'/]*:8443\b")
# Plays that check the backend's plain port, and how many times.
_CHECKS = {
    "playbooks/deploy-service-auth.yml": 1,
    "playbooks/fix-backend-clean-restart.yml": 1,
    "playbooks/sync-user-backend.yml": 1,
    "playbooks/update-node.yml": 2,
    "setup-user-backend.yml": 1,
}


class _Loader(yaml.SafeLoader):
    """SafeLoader that reads Ansible's own tags (``!vault``, ``!unsafe``) as None."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _plays(path: Path) -> list[dict]:
    documents = yaml.load_all(path.read_text(encoding="utf-8"), Loader=_Loader)  # nosec B506 -- a SafeLoader
    return [
        play for doc in documents if isinstance(doc, list) for play in doc if isinstance(play, dict) and "hosts" in play
    ]


def _playbooks() -> list[Path]:
    return sorted([*_ANSIBLE.glob("*.yml"), *(_ANSIBLE / "playbooks").glob("*.yml")])


def _ports_set_by(play: dict) -> list[str]:
    return [name for name in _PORT_NAMES if name in (play.get("vars") or {})]


def _port_checks(play: dict) -> list[dict]:
    """The play's uri / wait_for tasks that read ``backend_port``."""
    found = []
    for section in ("pre_tasks", "tasks", "post_tasks"):
        for task in play.get(section) or []:
            for module in ("uri", "wait_for", "ansible.builtin.uri", "ansible.builtin.wait_for"):
                args = task.get(module)
                if isinstance(args, dict) and "backend_port" in f"{args.get('url')} {args.get('port')}":
                    found.append({**task, "_args": args})
    return found


def test_the_sweep_reads_the_playbooks() -> None:
    assert len(_playbooks()) > 50
    assert sum(len(_plays(path)) for path in _playbooks()) > 50


def test_no_play_sets_the_backend_ports_itself() -> None:
    found = {(path.name, name) for path in _playbooks() for play in _plays(path) for name in _ports_set_by(play)}
    assert found == _STILL_SET


def test_a_play_that_sets_the_port_is_seen(tmp_path: Path) -> None:
    """Control: the override the deploy plays carried is reported."""
    playbook = tmp_path / "play.yml"
    playbook.write_text("- hosts: backend\n  vars:\n    backend_port: 8443\n", encoding="utf-8")
    assert [_ports_set_by(play) for play in _plays(playbook)] == [["backend_port"]]


def test_no_playbook_sends_plain_http_to_the_tls_port() -> None:
    assert _PLAIN_HTTP_TO_TLS.search("curl http://localhost:8443/api/health")
    offenders = [path.name for path in _playbooks() if _PLAIN_HTTP_TO_TLS.search(path.read_text(encoding="utf-8"))]
    assert offenders == []


@pytest.mark.parametrize(("rel", "count"), sorted(_CHECKS.items()))
def test_the_plain_port_is_checked_on_the_backend_host(rel: str, count: int) -> None:
    checks = [(play, task) for play in _plays(_ANSIBLE / rel) for task in _port_checks(play)]
    assert len(checks) == count
    for play, task in checks:
        args = task["_args"]
        assert "127.0.0.1" in (args.get("url") or args.get("host")), f"{rel}: {task['name']}"
        if play["hosts"] == "localhost":
            assert task.get("delegate_to") == "{{ node_id }}", f"{rel}: {task['name']} runs on the controller"
        else:
            assert "delegate_to" not in task, f"{rel}: {task['name']} runs on another host"


def test_a_play_without_the_backend_role_loads_the_port() -> None:
    """Static inventories define no ``backend_port``: a play reading it needs the role's default or the vars file."""
    readers = [*(rel for rel in _CHECKS if rel.startswith("playbooks/")), "playbooks/diagnose-backend-crash.yml"]
    readers += ["playbooks/fix-backend-environment.yml", "playbooks/fix-backend-symlink.yml"]
    for rel in readers:
        plays = [play for play in _plays(_ANSIBLE / rel) if re.search(r"\bbackend_port\b", str(play))]
        assert plays, rel
        assert all(_ENV_VARS in (play.get("vars_files") or []) for play in plays), rel
