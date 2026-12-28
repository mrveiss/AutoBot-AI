# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Both services that run ``deploy.yml`` themselves give it a real inventory (#15348).

A bare ``-i "<host>,"`` gives Ansible no directory to find ``group_vars/`` in, so ``deploy.yml`` had to
load ``inventory/group_vars/all.yml`` by name, which outranks every role default. The services run here
for real with only the subprocess faked: what counts is the inventory as it stands when Ansible starts.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from services import ansible_utils, temp_inventory

_BACKEND = Path(__file__).resolve().parents[2]
_ANSIBLE = _BACKEND / "ansible"
_HOST = "192.0.2.10"
_RECAP = f"PLAY RECAP ****\n{_HOST}   : ok=3  changed=1  unreachable=0  failed=0  skipped=0\n"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"_real_{name}_15348", _BACKEND / "services" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def modules():
    """conftest stubs both services; load the real files and restore sys.modules after."""
    before = dict(sys.modules)
    try:
        yield {name: _load(name) for name in ("blue_green", "deployment")}
    finally:
        for key in set(sys.modules) - set(before):
            del sys.modules[key]
        sys.modules.update(before)


@pytest.fixture()
def scratch(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "ansible_tmp"
    monkeypatch.setattr(temp_inventory, "ANSIBLE_LOCAL_TMP", str(root))
    return root


def _record_start(monkeypatch, returncode: int = 0) -> dict:
    """Fake the subprocess; record argv and what its inventory gives Ansible at that moment."""
    seen: dict = {}

    class _Proc:
        def __init__(self) -> None:
            self.returncode = returncode

        async def communicate(self):
            return _RECAP.encode(), None

    async def fake_exec(*argv, **_kw):
        inventory = Path(argv[argv.index("-i") + 1])
        seen["argv"], seen["inventory"] = list(argv), inventory
        text = await asyncio.to_thread(inventory.read_text, encoding="utf-8")
        seen["hosts"] = list(yaml.safe_load(text)["all"]["hosts"])
        seen["group_vars"] = (inventory.parent / "group_vars").resolve()
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return seen


def _role_deploy(modules):
    service = modules["deployment"].DeploymentService()
    service.ansible_dir = _ANSIBLE
    service._find_ansible_playbook = lambda: "ansible-playbook"
    return service._execute_ansible_playbook(_HOST, ["frontend"], "autobot", 22)


def _blue_green_deploy(modules):
    service = modules["blue_green"].BlueGreenService()
    service.ansible_dir = _ANSIBLE
    node = SimpleNamespace(ip_address=_HOST, ssh_user="autobot", ssh_port=22, node_id="n1")
    return service._deploy_roles_to_node(node, ["redis"])


@pytest.mark.parametrize("deploy", [_role_deploy, _blue_green_deploy])
def test_deploy_yml_starts_with_the_one_host_and_the_real_group_vars(modules, scratch, monkeypatch, deploy) -> None:
    seen = _record_start(monkeypatch)
    assert asyncio.run(deploy(modules))
    assert any(arg.endswith("/deploy.yml") for arg in seen["argv"])
    assert seen["hosts"] == [_HOST]
    assert seen["group_vars"] == (_ANSIBLE / "inventory" / "group_vars").resolve()
    assert list(scratch.iterdir()) == [], "the inventory directory was left behind"
    assert (_ANSIBLE / "inventory" / "group_vars" / "all.yml").is_file(), "the cleanup followed the link"


def test_a_failed_role_deploy_leaves_no_inventory_behind(modules, scratch, monkeypatch) -> None:
    _record_start(monkeypatch, returncode=2)
    with pytest.raises(RuntimeError, match="Ansible playbook failed"):
        asyncio.run(_role_deploy(modules))
    assert list(scratch.iterdir()) == []


def test_an_ansible_dir_without_group_vars_starts_nothing(modules, scratch, monkeypatch, tmp_path) -> None:
    """Without the facts deploy.yml would fall back to role defaults, so the run is refused instead."""
    seen = _record_start(monkeypatch)
    service = modules["deployment"].DeploymentService()
    service.ansible_dir = tmp_path
    service._find_ansible_playbook = lambda: "ansible-playbook"
    (tmp_path / "deploy.yml").write_text("---\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="group_vars"):
        asyncio.run(service._execute_ansible_playbook(_HOST, ["frontend"]))
    assert seen == {} and list(scratch.iterdir()) == []


def test_two_runs_from_different_ansible_dirs_do_not_share_a_link(scratch, tmp_path) -> None:
    """The executor runs from code_source, these services from the installed copy: neither may move the other's link."""
    other = tmp_path / "other"
    (other / "inventory" / "group_vars").mkdir(parents=True)

    async def both() -> None:
        async with temp_inventory.single_host_inventory("a", _ANSIBLE) as first:
            async with temp_inventory.single_host_inventory("b", other) as second:
                assert (first.parent / "group_vars").resolve() == (_ANSIBLE / "inventory" / "group_vars").resolve()
                assert (second.parent / "group_vars").resolve() == (other / "inventory" / "group_vars").resolve()

    asyncio.run(both())


def test_a_run_given_no_inventory_still_names_the_bare_host(monkeypatch, tmp_path) -> None:
    """Purge, replication and promotion pass none and read no group_vars; they keep their command."""
    argv: list = []

    async def fake_exec(*args, **_kw):
        argv.extend(args)
        return SimpleNamespace(returncode=0, communicate=_communicate)

    async def _communicate():
        return _RECAP.encode(), None

    monkeypatch.setattr(ansible_utils.asyncio, "create_subprocess_exec", fake_exec)
    run = ansible_utils.run_single_host_playbook(tmp_path, tmp_path / "p.yml", _HOST, "u", 22, timeout=5)
    assert asyncio.run(run) is None
    assert argv[argv.index("-i") + 1] == f"{_HOST},"
