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
_ROLE_DEFAULTS = "roles/backend/defaults/main.yml"
# A host may be a Jinja expression, which holds spaces and quotes.
_PLAIN_HTTP_TO_TLS = re.compile(r"http://(?:\{\{[^{}\n]*\}\}|[^\s\"'/{])*:8443\b")
_UVICORN_ON_TLS = re.compile(r"uvicorn\b.*--port[ =]8443\b")
# Plays that run the whole backend role: they bind loopback (the role widens that on WSL2), and take the port
# from the inventory or the role.
_DEPLOYS = (
    "playbooks/deploy-backend-local.yml",
    "playbooks/deploy-backend-remote.yml",
)
_REPAIR = "playbooks/fix-backend-environment.yml"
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


def _keys_set_by(node: object, names: tuple[str, ...]) -> list[str]:
    """*names* used as a key at any depth: play, role, block or task ``vars``, role parameters, ``set_fact``."""
    if isinstance(node, list):
        return [name for item in node for name in _keys_set_by(item, names)]
    if not isinstance(node, dict):
        return []
    return [name for key, value in node.items() for name in ([key] if key in names else _keys_set_by(value, names))]


def _ports_set_by(node: object) -> list[str]:
    return _keys_set_by(node, _PORT_NAMES)


def _load(rel: str) -> dict:
    return yaml.safe_load((_ANSIBLE / rel).read_text(encoding="utf-8"))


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


@pytest.mark.parametrize(
    "play",
    [
        {"vars": {"backend_port": 8443}},
        {"roles": [{"role": "backend", "backend_port": 8443}]},
        {"roles": [{"role": "backend", "vars": {"backend_port": 8443}}]},
        {"tasks": [{"block": [{"set_fact": {"backend_port": 8443}}]}]},
        {"tasks": [{"include_role": {"name": "backend"}, "vars": {"backend_port": 8443}}]},
    ],
)
def test_a_play_that_sets_the_port_is_seen(play: dict) -> None:
    """Control: an override is reported wherever Ansible accepts one."""
    assert _ports_set_by(play) == ["backend_port"]


@pytest.mark.parametrize("name", _PORT_NAMES)
def test_the_shared_vars_file_agrees_with_the_role(name: str) -> None:
    """The check plays read the vars file and the deploy plays the role: a different value would split them."""
    role, shared = _load(_ROLE_DEFAULTS), _load(f"playbooks/{_ENV_VARS}")
    assert role["backend_port"] != role["backend_nginx_port"]
    assert shared["backend_port"] == role["backend_port"]
    assert shared.get(name, role[name]) == role[name]


@pytest.mark.parametrize("rel", _DEPLOYS)
def test_a_deploying_play_binds_loopback_and_leaves_the_port_to_the_role(rel: str) -> None:
    plays = [play for play in _plays(_ANSIBLE / rel) if "backend_host" in (play.get("vars") or {})]
    assert len(plays) == 1, rel
    assert plays[0]["vars"]["backend_host"] == "127.0.0.1"
    assert _ENV_VARS not in (plays[0].get("vars_files") or []), f"{rel}: the vars file would replace backend_host"


def test_the_repair_renders_the_unit_the_updater_renders() -> None:
    """The repair runs only the role's unit tasks, not its WSL2 step, so an address of its own would narrow or widen
    the listener until the next update. Address and port both come from the file the updater loads."""
    (play,) = _plays(_ANSIBLE / _REPAIR)
    assert play["vars_files"] == [_ENV_VARS]
    assert _keys_set_by(play, ("backend_host", *_PORT_NAMES)) == []
    assert {"backend_host", "backend_port"} <= _load(f"playbooks/{_ENV_VARS}").keys()
    updater = (_ANSIBLE / "playbooks" / "update-all-nodes.yml").read_text(encoding="utf-8")
    assert f"file: {_ENV_VARS}" in updater


@pytest.mark.parametrize(
    ("pattern", "bad"),
    [
        (_PLAIN_HTTP_TO_TLS, "curl http://localhost:8443/api/health"),
        (_PLAIN_HTTP_TO_TLS, "url: http://{{ hostvars['a']['ansible_host'] | default('x') }}:8443/api"),
        (_UVICORN_ON_TLS, "venv/bin/uvicorn main:app --host 0.0.0.0 --port 8443 --workers 1"),
    ],
)
def test_no_playbook_uses_the_tls_port_for_plain_http(pattern: re.Pattern, bad: str) -> None:
    assert pattern.search(bad), "control: the pattern must match the defect"
    offenders = [path.name for path in _playbooks() if pattern.search(path.read_text(encoding="utf-8"))]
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
    readers.append("playbooks/fix-backend-symlink.yml")
    for rel in readers:
        plays = [play for play in _plays(_ANSIBLE / rel) if re.search(r"\bbackend_port\b", str(play))]
        assert plays, rel
        assert all(_ENV_VARS in (play.get("vars_files") or []) for play in plays), rel
