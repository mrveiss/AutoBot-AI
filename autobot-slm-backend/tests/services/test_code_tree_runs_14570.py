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

from autobot_shared.eventually import eventually
from services import code_tree_lock as tree

_SLM = Path(__file__).resolve().parents[2]
_FLEET = "update-all-nodes.yml"
_REAL_EXEC = asyncio.create_subprocess_exec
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

    broken = tree.CodeTreeUnlockable("the lock file cannot be opened").result("manage-service.yml")
    success, cause = tracker.log_restart_result("slm-agent", "node", 180, broken)
    assert tracker.tracker_after_restart({"count": 1}, success, cause)["count"] == 2, "no wait cures this one"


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


# --- cancelling a run from the infrastructure page (#23955) -------------------------------


@pytest.fixture()
def cancellable(executor, infra, monkeypatch):
    """``start(script)`` runs a shell script as the playbook, through the page's own task; the process is real."""
    monkeypatch.setattr(infra, "KILL_GRACE_S", 1)
    monkeypatch.setattr(infra.asyncio, "create_subprocess_exec", _REAL_EXEC)
    monkeypatch.setattr(infra, "_stream_process_output", _read_lines)

    async def _start(script: str):
        execution = infra.PlaybookExecution(
            execution_id="e1", playbook_id="p", status=infra.PlaybookStatus.RUNNING, triggered_by="t"
        )
        monkeypatch.setattr(infra, "build_playbook_command", lambda *_a: ["sh", "-c", script])
        playbook = SimpleNamespace(playbook_file="restart.yml", tags=[], variables={})
        run = infra._run_on_code_tree(execution, playbook, ("restart.yml", "inventory"), None, {})
        monkeypatch.setitem(infra._executions, "e1", execution)
        monkeypatch.setitem(infra._tasks, "e1", asyncio.create_task(run))
        return execution

    return _start


async def _read_lines(process, execution) -> None:
    async for line in process.stdout:
        execution.output.append(line.decode().strip())


async def _until(condition) -> bool:
    for _ in range(200):
        if condition():
            return True
        await asyncio.sleep(0.05)
    return False


def _is_running(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


@pytest.mark.asyncio
async def test_cancel_stops_the_playbook_and_its_workers_before_it_answers(infra, cancellable):
    execution = await cancellable("sleep 60 & echo worker $!; echo playbook $$; wait")
    assert await _until(lambda: any(line.startswith("playbook ") for line in execution.output))
    pids = [int(line.split()[1]) for line in execution.output if line.startswith(("worker ", "playbook "))]
    assert len(pids) == 2 and all(_is_running(pid) for pid in pids)
    answer = await infra.cancel_execution("e1", {})
    assert not any(_is_running(pid) for pid in pids)
    assert answer.execution.status == infra.PlaybookStatus.CANCELLED and answer.execution.completed_at
    assert any("half changed" in line for line in execution.output)


@pytest.mark.asyncio
async def test_a_run_cancelled_while_it_waits_for_the_checkout_never_starts(
    executor, infra, cancellable, tmp_path, monkeypatch
):
    waiting, real = [], tree._try
    monkeypatch.setattr(tree, "_try", lambda *args: real(*args) or waiting.append(args))
    started = tmp_path / "started"
    async with tree.tree_for_writing(_root(executor), "git pull"):
        await cancellable(f"touch {started}")
        await eventually(lambda: waiting, watch=infra._tasks["e1"])
        await infra.cancel_execution("e1", {})
        assert infra._tasks["e1"].cancelled(), "nothing is left that could start it once the checkout is free"
    assert not started.exists()


async def _start_through_the_page(infra, monkeypatch, name: str = "restart.yml") -> str:
    """Start a playbook as the page does, with only its secrets and inventory replaced; returns the execution id."""
    secrets = SimpleNamespace(
        resolve_deploy_secrets=AsyncMock(return_value={}), DeploySecretUnavailable=RuntimeError, refusal_result=dict
    )
    inventory = SimpleNamespace(_generate_dynamic_inventory=AsyncMock(return_value=Path("inventory")))
    monkeypatch.setitem(sys.modules, "services.ansible_secrets", secrets)
    monkeypatch.setitem(sys.modules, "api.setup_wizard", inventory)
    page = SimpleNamespace(id="p", name="P", playbook_file=name, tags=[], variables={})
    monkeypatch.setattr(infra, "AVAILABLE_PLAYBOOKS", [page])

    request = infra.ExecutePlaybookRequest(playbook_id="p")
    return (await infra.execute_playbook(request, {"sub": "t"})).execution.execution_id


@pytest.mark.asyncio
async def test_a_cancelled_run_stays_cancelled_when_its_task_ends(infra, monkeypatch):
    """The runner used to write its own result over it."""
    waiting = asyncio.Event()

    async def _never(*_a) -> None:
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(infra, "_run_on_code_tree", _never)
    monkeypatch.setattr(infra, "provision_before_raw_update", AsyncMock(return_value=[]))
    execution_id = await _start_through_the_page(infra, monkeypatch)
    await asyncio.wait_for(waiting.wait(), timeout=10)
    await infra.cancel_execution(execution_id, {})
    await asyncio.sleep(0)
    assert infra._executions[execution_id].status == infra.PlaybookStatus.CANCELLED
    assert execution_id not in infra._tasks


@pytest.mark.asyncio
async def test_a_cancel_lets_a_role_installation_finish_and_starts_no_playbook(infra, monkeypatch):
    """Cut short, it could leave a node with half a package installed."""
    from services import pending_role_provisioning as roles

    begun, may_end, ended = asyncio.Event(), asyncio.Event(), []

    async def _install(node_id: str, **_k) -> str:
        begun.set()
        await may_end.wait()
        ended.append(node_id)
        return "done"

    playbook = AsyncMock(return_value=0)
    monkeypatch.setattr(infra, "_run_on_code_tree", playbook)
    monkeypatch.setattr(infra, "provision_before_raw_update", roles.provision_before_raw_update)
    monkeypatch.setattr(roles, "_raw_update_targets", AsyncMock(return_value=["one", "two"]))
    monkeypatch.setattr(roles, "provision_pending_roles", _install)
    execution_id = await _start_through_the_page(infra, monkeypatch, _FLEET)
    await asyncio.wait_for(begun.wait(), timeout=10)
    await infra.cancel_execution(execution_id, {})
    may_end.set()
    assert await _until(lambda: ended)
    await eventually(lambda: execution_id not in infra._tasks)  # only that task could begin the second one
    assert ended == ["one"], "the second node's installation must not begin"
    assert playbook.await_count == 0
    assert infra._executions[execution_id].status == infra.PlaybookStatus.CANCELLED
