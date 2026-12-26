# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#14570: both ways to start a playbook, the executor and the infrastructure page, run on the held checkout.

The modules are the real ones, loaded by path because the conftest replaces ``services``. The sync and the
start of ansible are replaced; the lock is real.
"""

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import code_tree_lock as tree

_SLM = Path(__file__).resolve().parents[2]
_FLEET = "update-all-nodes.yml"
_RECAP = "PLAY RECAP ****\nnode : ok=2  changed=0  unreachable=0  failed=0  skipped=0\n"


def _load(rel: str):
    spec = importlib.util.spec_from_file_location("_real_14570_" + rel.replace("/", "_"), _SLM / rel)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def pe():
    before = dict(sys.modules)
    try:
        yield _load("services/playbook_executor.py")
    finally:
        for key in set(sys.modules) - set(before):
            del sys.modules[key]
        sys.modules.update(before)


@pytest.fixture()
def executor(pe, tmp_path, monkeypatch):
    """An executor on a checkout, whose ansible run is recorded in ``executor.started``."""
    ansible = tmp_path / "code_source" / "autobot-slm-backend" / "ansible"
    ansible.mkdir(parents=True)
    (tmp_path / "code_source" / ".git").mkdir()
    for name in (_FLEET, "restart.yml"):
        (ansible / name).write_text("- hosts: all\n", encoding="utf-8")
    monkeypatch.setattr(tree, "_POLL_S", 0.02)
    monkeypatch.setattr(tree, "head_commit", AsyncMock(return_value="a" * 40))
    monkeypatch.setattr(pe, "resolve_deploy_secrets", AsyncMock(return_value={}))
    monkeypatch.setattr(pe, "merge_run_vars", AsyncMock(side_effect=lambda s, e, *_: ({**s, **(e or {})}, ())))
    monkeypatch.setattr(pe, "with_limit_proof", lambda result, *_a, **_k: result)
    made = pe.PlaybookExecutor(ansible_dir=ansible)
    made.started, made.vars = [], []

    async def _run(cmd, *_a, **_k):
        made.started.append(cmd)
        return {"output": _RECAP, "returncode": 0, "timed_out": False, "detached": False}

    monkeypatch.setattr(made, "_update_code_source", AsyncMock(return_value=None))
    monkeypatch.setattr(made, "_select_inventory", AsyncMock(return_value=(ansible / "inventory", None)))
    monkeypatch.setattr(made, "_stage_extra_vars", lambda merged, *_a: made.vars.append(dict(merged)))
    monkeypatch.setattr(made, "_run_subprocess", _run)
    return made


def _root(executor) -> Path:
    return executor.ansible_dir.parent.parent


@pytest.mark.asyncio
async def test_a_run_holds_the_lock_in_its_own_command_and_tells_the_playbook(executor):
    result = await executor.execute_playbook(_FLEET)
    (cmd,), (given,) = executor.started, executor.vars
    assert result["success"] is True and result["code_commit"] == "a" * 40 and result["code_refreshed"] is True
    assert cmd[0] == "flock" and str(tree.lock_path(_root(executor))) in cmd
    assert given["code_source_sync"] == "done"


@pytest.mark.asyncio
async def test_a_run_beside_another_says_which_code_it_used(executor):
    async with executor.code_tree("deploy.yml"):
        result = await executor.execute_playbook("restart.yml")
    assert result["success"] is True and result["code_refreshed"] is False
    assert "aaaaaaaaaa" in result["output"].splitlines()[0]
    assert executor._update_code_source.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "starts"), [(_FLEET, 0), ("restart.yml", 1)])
async def test_after_a_failed_sync_only_the_fleet_update_is_refused(executor, name, starts):
    executor._update_code_source.return_value = "git fetch exited 1"
    result = await executor.execute_playbook(name)
    assert len(executor.started) == starts and result["success"] is bool(starts)
    assert "git fetch exited 1" in result["output"]


@pytest.mark.asyncio
async def test_a_self_update_in_a_busy_checkout_is_refused_by_name_and_starts_nothing(executor, monkeypatch):
    monkeypatch.setattr(tree, "UPDATE_WAIT_S", 0.1)
    async with executor.code_tree("deploy.yml"):
        result = await executor.execute_playbook(_FLEET, detach=True)
    assert result["success"] is False and "deploy.yml" in result["output"] and not executor.started


def test_a_restart_that_never_started_is_no_failed_attempt():
    """Or a long update would drive every waiting node to the limit that asks for a person."""
    from services import service_remediation_tracker as tracker

    refused = tree.CodeTreeBusy("in use by update-all-nodes.yml").result("manage-service.yml")
    success, cause = tracker.log_restart_result("slm-agent", "node", 180, refused)
    assert success is False and cause == tracker.NOT_STARTED
    assert tracker.tracker_after_restart({"count": 1}, success, cause)["count"] == 1
    assert tracker.tracker_after_restart({"count": 1}, False, "unreachable")["count"] == 2
    assert tracker.attempts_after_failure(1, None) == 2


@pytest.fixture()
def infra(executor, monkeypatch):
    """The infrastructure page's module, starting playbooks on the executor's checkout."""
    module = _load("api/infrastructure.py")
    holder = SimpleNamespace(get_playbook_executor=lambda: executor)
    monkeypatch.setitem(sys.modules, "services.playbook_executor", holder)
    monkeypatch.setattr(sys.modules["services"], "playbook_executor", holder, raising=False)
    monkeypatch.setattr(module, "_get_ansible_environment", lambda: {})
    monkeypatch.setattr(module, "_stream_process_output", AsyncMock())

    async def _exec(*argv, **_k):
        executor.started.append(list(argv))
        return SimpleNamespace(wait=AsyncMock(return_value=0))

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", _exec)
    return module


async def _infra_run(infra, name: str):
    execution = infra.PlaybookExecution(
        execution_id="e1", playbook_id="p", status=infra.PlaybookStatus.PENDING, triggered_by="t"
    )
    playbook = SimpleNamespace(playbook_file=name, tags=[], variables={})
    code = await infra._run_on_code_tree(execution, playbook, (name, "inventory"), None, {})
    return code, "\n".join(execution.output)


@pytest.mark.asyncio
async def test_the_infrastructure_page_runs_on_the_held_checkout(executor, infra):
    code, _ = await _infra_run(infra, "restart.yml")
    ((flock, *rest),) = executor.started
    assert code == 0 and flock == "flock" and str(tree.lock_path(_root(executor))) in rest
    assert any("code_source_sync" in arg for arg in rest)


@pytest.mark.asyncio
async def test_the_infrastructure_page_refuses_a_fleet_update_after_a_failed_sync(executor, infra):
    executor._update_code_source.return_value = "git fetch exited 1"
    code, output = await _infra_run(infra, _FLEET)
    assert code != 0 and "git fetch exited 1" in output and not executor.started


@pytest.mark.asyncio
async def test_the_infrastructure_page_says_so_when_the_checkout_stays_busy(executor, infra, monkeypatch):
    monkeypatch.setattr(tree, "READER_WAIT_S", 0.1)

    async def _hold(done: asyncio.Event, held: asyncio.Event) -> None:
        async with tree.tree_for_writing(_root(executor), "git pull"):
            held.set()
            await done.wait()

    done, held = asyncio.Event(), asyncio.Event()
    writer = asyncio.create_task(_hold(done, held))
    await held.wait()
    try:
        code, output = await _infra_run(infra, "restart.yml")
    finally:
        done.set()
        await writer
    assert code == tree.TREE_BUSY_EXIT and "git pull" in output and not executor.started
