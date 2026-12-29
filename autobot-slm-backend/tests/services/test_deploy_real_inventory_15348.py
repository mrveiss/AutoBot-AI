# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The services that run ``deploy.yml`` or the enrollment themselves give it a real inventory (#15348, #24074).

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
from unittest.mock import AsyncMock

import pytest
import yaml

from autobot_shared import subprocess_reap
from services import ansible_utils, deploy_inventory, temp_inventory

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
        seen["all"] = yaml.safe_load(text)["all"]
        seen["hosts"] = list(seen["all"]["hosts"])
        seen["group_vars"] = (inventory.parent / "group_vars").resolve()
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return seen


def _node(roles=(), detected=()) -> SimpleNamespace:
    return SimpleNamespace(
        ip_address=_HOST,
        ssh_user="autobot",
        ssh_port=22,
        node_id="n1",
        roles=list(roles),
        detected_roles=list(detected),
    )


def _role_deploy(modules, node=None, roles=("frontend",)):
    service = modules["deployment"].DeploymentService()
    service.ansible_dir = _ANSIBLE
    service._find_ansible_playbook = lambda: "ansible-playbook"
    return service._execute_ansible_playbook(node or _node(), list(roles), "autobot", 22)


def _blue_green_deploy(modules, node=None, roles=("redis",)):
    service = modules["blue_green"].BlueGreenService()
    service.ansible_dir = _ANSIBLE
    return service._deploy_roles_to_node(node or _node(), list(roles))


def _enrollment(modules):
    service = modules["deployment"].DeploymentService()
    service.ansible_dir = _ANSIBLE
    service._find_ansible_playbook = lambda: "ansible-playbook"
    service._get_slm_public_key = AsyncMock(return_value="")
    return service._execute_enrollment_playbook(_HOST, "n1", "autobot", 22)


def test_the_enrollment_starts_with_the_one_host_and_the_real_group_vars(modules, scratch, monkeypatch) -> None:
    seen = _record_start(monkeypatch)
    assert asyncio.run(_enrollment(modules))
    assert any(arg.endswith("/enroll-slm-agent.yml") for arg in seen["argv"])
    assert seen["hosts"] == [_HOST]
    assert seen["group_vars"] == (_ANSIBLE / "inventory" / "group_vars").resolve()
    assert list(scratch.iterdir()) == [], "the inventory directory was left behind"


@pytest.mark.parametrize("name", ["enroll-node", "enroll-slm-agent", "enroll-local"])
def test_an_enroll_play_does_not_outrank_the_inventory(name) -> None:
    """``vars_files`` outranks a value that is set for one host or group, without a message (#24074)."""
    (play,) = yaml.safe_load((_ANSIBLE / "playbooks" / f"{name}.yml").read_text(encoding="utf-8"))
    assert "vars_files" not in play
    first = play["pre_tasks"][0]
    assert first["ansible.builtin.include_vars"]["file"].endswith("/inventory/group_vars/all.yml")
    assert first["when"] == "autobot is not defined"
    assert first["tags"] == ["always"]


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
        asyncio.run(service._execute_ansible_playbook(_node(), ["frontend"]))
    assert seen == {} and list(scratch.iterdir()) == []


def test_a_rollback_whose_redeploy_fails_leaves_the_green_node_its_roles(modules, monkeypatch) -> None:
    """It went on: green was purged and the rollback reported as complete, with the roles running nowhere (#24073)."""
    service = modules["blue_green"].BlueGreenService()
    blue, green = _node(["frontend"]), _node(["frontend", "redis"])
    deployment = SimpleNamespace(
        green_node_id="green",
        blue_node_id="blue",
        borrowed_roles=["redis"],
        blue_roles=["redis"],
        green_original_roles=["frontend"],
    )
    service._get_node = AsyncMock(side_effect=lambda _db, name: green if name == "green" else blue)
    service._stop_role_services = AsyncMock()
    service._deploy_roles_to_node = AsyncMock(return_value=False)
    monkeypatch.setattr(modules["blue_green"], "roles_to_undo", AsyncMock(return_value=["redis"]))
    with pytest.raises(RuntimeError, match="blue node"):
        asyncio.run(service._rollback_restore_blue(AsyncMock(), deployment))
    assert green.roles == ["frontend", "redis"] and blue.roles == ["frontend"]


def test_two_runs_from_different_ansible_dirs_do_not_share_a_link(scratch, tmp_path) -> None:
    """The executor runs from code_source, these services from the installed copy: neither may move the other's link."""
    other = tmp_path / "other"
    (other / "inventory" / "group_vars").mkdir(parents=True)
    (other / "inventory" / "group_vars" / "all.yml").write_text("---\n", encoding="utf-8")

    async def both() -> None:
        async with temp_inventory.single_host_inventory("a", {}, (), _ANSIBLE) as first:
            async with temp_inventory.single_host_inventory("b", {}, (), other) as second:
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


def test_a_group_vars_directory_without_the_shared_file_is_refused(scratch, tmp_path) -> None:
    """The directory alone is not enough: deploy.yml used to name all.yml, and failed without it."""
    (tmp_path / "inventory" / "group_vars").mkdir(parents=True)

    async def enter() -> None:
        async with deploy_inventory.role_deploy_inventory(_node(), ["frontend"], tmp_path):
            raise AssertionError("the run would have started")

    with pytest.raises(RuntimeError, match="group_vars"):
        asyncio.run(enter())
    assert list(scratch.iterdir()) == []


def test_a_cancelled_role_deploy_stops_ansible_before_its_inventory_goes(modules, scratch, monkeypatch) -> None:
    """The run must not outlive the call: it would go on deploying, with its inventory gone."""
    events: list[str] = []
    started = asyncio.Event()

    class _Proc:
        returncode, pid = None, 0

        async def communicate(self):
            started.set()
            await asyncio.Event().wait()

    async def fake_exec(*_argv, **kw):
        assert kw["start_new_session"] is True
        return _Proc()

    async def fake_kill(_process, **stop):
        assert stop["process_group"] is True
        events.append("killed with inventory" if list(scratch.iterdir()) else "killed too late")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(subprocess_reap, "kill_and_reap", fake_kill)

    async def run() -> None:
        task = asyncio.ensure_future(_role_deploy(modules))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert events == ["killed with inventory"] and list(scratch.iterdir()) == []
