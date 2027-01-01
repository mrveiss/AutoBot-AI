# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#14570: nobody changes the ``code_source`` checkout under a playbook run that uses it.

Real git checkouts, real ``flock`` and real processes; only the sync itself is replaced where a test is
about who may sync and when.
"""

import ast
import asyncio
import fcntl
import os
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml

from autobot_shared.eventually import eventually
from autobot_shared.isolated_git import git, isolated_git_env, make_repo
from autobot_shared.subprocess_reap import kill_and_reap
from services import code_tree_lock as tree
from services.rollback_target import DEFAULT_DEPLOY_REF

_SLM = Path(__file__).resolve().parents[2]
_SCRIPT = _SLM / "scripts" / "sync_code_tree.sh"


def _git(repo: Path, *args: str) -> str:
    return git(repo, *args).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "file").write_text(text, encoding="utf-8")
    _git(repo, "add", "file")
    _git(repo, "commit", "-q", "--no-verify", "-m", text)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``code_source``, cloned from an origin that is one commit ahead of it."""
    origin = make_repo(tmp_path / "origin")
    _commit(origin, "one")
    root = tmp_path / "install" / "code_source"
    root.parent.mkdir()
    _git(origin, "clone", "-q", str(origin), str(root))
    _commit(origin, "two")
    (root / "autobot-slm-backend" / "ansible").mkdir(parents=True)
    monkeypatch.setattr(tree, "_POLL_S", 0.02)
    monkeypatch.setattr(tree, "UPDATE_WAIT_S", 20)
    monkeypatch.setattr(tree, "READER_WAIT_S", 20)
    return root


@pytest.fixture()
def refused(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Who found a lock taken, in order: a run in this list is waiting, however slow the machine is."""
    names: list[str] = []
    real = tree._try

    def _try(fd: int, mode: int, purpose: str) -> bool:
        got = real(fd, mode, purpose)
        if not got:
            names.append(purpose)
        return got

    monkeypatch.setattr(tree, "_try", _try)
    return names


def _ansible(root: Path) -> Path:
    return root / "autobot-slm-backend" / "ansible"


def _free(root: Path, mode: int = fcntl.LOCK_EX) -> bool:
    """Whether another process could take the checkout's lock now."""
    flag = "--exclusive" if mode == fcntl.LOCK_EX else "--shared"
    return subprocess.run(["flock", flag, "--nonblock", str(tree.lock_path(root)), "true"]).returncode == 0


def _free_within(root: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if _free(root):
            return True
        time.sleep(0.05)
    return False


def _has_ended(pid: int) -> bool:
    """Whether the process is gone, or dead and only waiting to be collected."""
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] == "Z"
    except (FileNotFoundError, ProcessLookupError):
        return True


class _Sync:
    """Stands in for the sync: counts its calls and checks that nobody else could read meanwhile."""

    def __init__(self, root: Path, failure: str | None = None) -> None:
        self.root, self.failure, self.calls = root, failure, 0

    async def __call__(self) -> str | None:
        self.calls += 1
        assert not _free(self.root, fcntl.LOCK_SH), "a sync holds the checkout exclusively"
        return self.failure


def _use(root: Path, sync: _Sync, purpose: str = "run.yml", **kwargs):
    return tree.tree_for_run(_ansible(root), purpose, sync, **kwargs)


# --- who may sync, and when ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_alone_syncs_and_then_only_shares(checkout):
    sync = _Sync(checkout)
    async with _use(checkout, sync) as use:
        assert use.notice() is None and use.commit == _git(checkout, "rev-parse", "HEAD")
        assert not _free(checkout) and _free(checkout, fcntl.LOCK_SH)
    assert sync.calls == 1 and _free(checkout)


@pytest.mark.asyncio
async def test_a_second_run_leaves_the_checkout_alone_and_names_its_commit(checkout):
    second = _Sync(checkout)
    async with _use(checkout, _Sync(checkout)):
        async with _use(checkout, second) as use:
            result = tree.with_code_used({"output": "PLAY", "returncode": 0}, use)
    assert second.calls == 0 and result["code_refreshed"] is False
    assert use.commit[:10] in result["output"].splitlines()[0] and result["output"].endswith("PLAY")


@pytest.mark.asyncio
async def test_a_failed_sync_travels_with_the_checkout(checkout):
    async with _use(checkout, _Sync(checkout, "git fetch exited 1")) as first:
        async with _use(checkout, _Sync(checkout)) as second:
            assert first.failure == second.failure == "git fetch exited 1"
            assert tree.playbook_vars(second) == {"code_source_sync": "failed"}
            assert tree.sync_failure_result("update-all-nodes.yml", True, second.failure)["success"] is False
    async with _use(checkout, _Sync(checkout)) as later:
        assert later.failure is None and tree.last_failure(checkout) is None


@pytest.mark.asyncio
async def test_a_sync_that_is_cut_short_is_not_recorded_as_done(checkout):
    tree.record_sync(checkout, None)

    async def _cancelled() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        async with _use(checkout, _cancelled):
            pass
    assert "interrupted" in tree.last_failure(checkout) and _free(checkout)


# --- the commit a fleet update deploys (#24548) --------------------------------------------


@pytest.mark.asyncio
async def test_the_fleet_update_names_its_deploy_refs_commit_not_the_checkouts_head(checkout):
    async def _sync_another_branch() -> None:
        _git(checkout, "fetch", "-q", "origin")
        _git(checkout, "checkout", "-q", "-b", "other")
        _commit(checkout, "three")

    async with tree.tree_for_run(_ansible(checkout), "update-all-nodes.yml", _sync_another_branch) as use:
        result = tree.with_code_used({"output": "", "returncode": 0}, use)
    assert result["deployed_commit"] == _git(checkout, "rev-parse", "origin/main")
    assert result["deployed_commit"] != result["code_commit"]


@pytest.mark.asyncio
async def test_a_rollback_names_its_own_commit_and_a_head_that_moves_later_changes_nothing(checkout):
    commit = _git(checkout, "rev-parse", "HEAD")
    async with _use(checkout, _Sync(checkout), "update-all-nodes.yml", commit=commit, must_sync=True) as use:
        _commit(checkout, "three")
        assert tree.with_code_used({"output": "", "returncode": 0}, use)["deployed_commit"] == commit


@pytest.mark.asyncio
async def test_another_playbook_names_no_deployed_commit(checkout):
    async with _use(checkout, _Sync(checkout)) as use:
        assert "deployed_commit" not in tree.with_code_used({"output": "", "returncode": 0}, use)


def test_the_default_deploy_ref_is_the_playbooks() -> None:
    plays = yaml.safe_load((_SLM / "ansible" / "playbooks" / "update-all-nodes.yml").read_text(encoding="utf-8"))
    assert {p["vars"]["deploy_ref"] for p in plays if "deploy_ref" in p.get("vars", {})} == {DEFAULT_DEPLOY_REF}


# --- a self-update is not starved ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_self_update_waits_for_the_current_run_and_holds_new_ones_back(checkout, refused):
    order: list[str] = []

    async def _run(name: str, **kwargs) -> None:
        async with _use(checkout, _Sync(checkout), name, **kwargs):
            order.append(name)
            await asyncio.sleep(0.05)

    async with _use(checkout, _Sync(checkout), "restart.yml"):
        update = asyncio.create_task(_run("update", must_sync=True))
        await eventually(lambda: "update" in refused, watch=update)
        later = asyncio.create_task(_run("later"))
        await eventually(lambda: "later" in refused, watch=later)
        assert order == [], "neither may start while the first run uses the checkout"
    await asyncio.gather(update, later)
    assert order == ["update", "later"]


@pytest.mark.asyncio
async def test_a_code_pull_waiting_for_a_run_holds_new_ones_back_too(checkout, refused):
    """It is the first step of an update of everything."""
    order: list[str] = []

    async def _pull() -> None:
        async with tree.tree_for_writing(checkout, "code pull"):
            order.append("pull")

    async def _run() -> None:
        async with _use(checkout, _Sync(checkout), "later.yml"):
            order.append("later")

    async with _use(checkout, _Sync(checkout), "restart.yml"):
        pull = asyncio.create_task(_pull())
        await eventually(lambda: "code pull" in refused, watch=pull)
        later = asyncio.create_task(_run())
        await eventually(lambda: "later.yml" in refused, watch=later)
        assert order == []
    await asyncio.gather(pull, later)
    assert order == ["pull", "later"]


@pytest.mark.asyncio
async def test_a_run_with_a_time_limit_does_not_wait_long(checkout, monkeypatch):
    monkeypatch.setattr(tree, "TIMED_RUN_WAIT_S", 0.1)
    async with tree.tree_for_writing(checkout, "code pull"):
        started = time.monotonic()
        with pytest.raises(tree.CodeTreeBusy, match="code pull"):
            async with _use(checkout, _Sync(checkout), timed=True):
                pass
    assert time.monotonic() - started < 10


@pytest.mark.asyncio
async def test_a_self_update_that_gives_up_names_the_run_in_its_way(checkout, monkeypatch):
    monkeypatch.setattr(tree, "UPDATE_WAIT_S", 0.2)
    sync = _Sync(checkout)
    async with _use(checkout, _Sync(checkout), "restart-service.yml"):
        with pytest.raises(tree.CodeTreeBusy, match="restart-service.yml") as busy:
            async with _use(checkout, sync, "update-all-nodes.yml", must_sync=True):
                pass
        assert busy.value.result("update-all-nodes.yml")["returncode"] == tree.TREE_BUSY_EXIT
        async with _use(checkout, _Sync(checkout), "next.yml"):
            pass  # new runs are no longer held back
    assert sync.calls == 0


@pytest.mark.asyncio
async def test_the_blocking_run_of_another_process_is_named_by_its_playbook(checkout, monkeypatch):
    monkeypatch.setattr(tree, "UPDATE_WAIT_S", 0.2)
    argv = tree.reader_argv(_ansible(checkout), ["sh", "-c", "echo up; sleep 60; true", "playbooks/deploy-full.yml"])
    other = subprocess.Popen(argv, stdout=subprocess.PIPE, start_new_session=True)
    try:
        other.stdout.readline()
        with pytest.raises(tree.CodeTreeBusy, match="deploy-full.yml"):
            async with _use(checkout, _Sync(checkout), must_sync=True):
                pass
    finally:
        os.killpg(other.pid, signal.SIGKILL)
        other.wait()


@pytest.mark.asyncio
async def test_two_runs_of_one_rollback_share_its_commit(checkout):
    first, second = _Sync(checkout), _Sync(checkout)
    commit = _git(checkout, "rev-parse", "HEAD")
    async with _use(checkout, first, commit=commit, must_sync=True):
        async with _use(checkout, second, commit=commit, must_sync=True) as use:
            assert use.notice() is None and use.commit == commit
    assert first.calls == second.calls == 0


# --- the lock lives exactly as long as the run --------------------------------------------


def test_the_command_holds_the_lock_and_reports_its_own_exit_code(checkout):
    argv = tree.reader_argv(_ansible(checkout), ["sh", "-c", "read _; exit 3"])
    run = subprocess.Popen(argv, stdin=subprocess.PIPE, start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while _free(checkout) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not _free(checkout) and _free(checkout, fcntl.LOCK_SH)
    finally:
        run.communicate(b"\n", timeout=10)
    assert run.returncode == 3 and _free(checkout)


def test_a_busy_checkout_has_its_own_exit_code_and_starts_nothing(checkout, monkeypatch, tmp_path):
    monkeypatch.setattr(tree, "READER_WAIT_S", 0)
    started = tmp_path / "started"
    with open(tree.lock_path(checkout), "w", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        done = subprocess.run(tree.reader_argv(_ansible(checkout), ["touch", str(started)]))
    assert done.returncode == tree.TREE_BUSY_EXIT and not started.exists()
    use = tree.TreeUse(locked=True)
    assert tree.with_code_used({"returncode": done.returncode, "output": ""}, use)["output"] == tree.TREE_BUSY_TEXT


def test_what_a_run_leaves_behind_does_not_keep_the_lock(checkout, tmp_path):
    """As ssh's ControlPersist process does; started the way ansible starts ssh, from Python."""
    pid_file = tmp_path / "pid"
    quiet = "stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, start_new_session=True"
    code = f"from subprocess import DEVNULL, Popen; p = Popen(['sleep', '60'], {quiet}); print(p.pid)"
    with pid_file.open("w", encoding="utf-8") as out:
        subprocess.run(tree.reader_argv(_ansible(checkout), [sys.executable, "-c", code]), check=True, stdout=out)
    left = int(pid_file.read_text(encoding="utf-8"))
    try:
        os.kill(left, 0)
        assert _free(checkout)
    finally:
        os.kill(left, signal.SIGKILL)


@pytest.mark.asyncio
async def test_a_stopped_run_keeps_the_lock_until_the_playbook_has_really_ended(checkout):
    """The playbook here goes on after SIGTERM, as ansible does for a moment while it finishes."""
    script = "trap 'echo asked to stop' TERM; echo up; while :; do sleep 0.1; done"
    argv = tree.reader_argv(_ansible(checkout), ["sh", "-c", script])
    run = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, start_new_session=True)
    await run.stdout.readline()
    stop = asyncio.create_task(kill_and_reap(run, process_group=True, terminate_first=True, grace=1))
    assert await asyncio.wait_for(run.stdout.readline(), timeout=10) == b"asked to stop\n"
    assert not _free(checkout), "the playbook is still running"
    await stop
    assert _has_ended(run.pid) and _free_within(checkout, 5)


def test_sudo_closes_descriptors_so_flock_waits_for_it(checkout):
    assert "--close" in tree.reader_argv(_ansible(checkout), ["sudo", "ansible-playbook"])
    assert "--no-fork" in tree.reader_argv(_ansible(checkout), ["ansible-playbook"])


@pytest.mark.parametrize(
    ("rel", "function"),
    [
        ("services/playbook_executor.py", "_run_subprocess"),
        ("services/ansible_utils.py", "run_single_host_playbook"),
        ("api/tls.py", "_run_ansible_playbook_async"),
        ("api/code_sync.py", "_run_python_provision_playbook"),
    ],
)
def test_every_caller_that_can_stop_a_run_gives_it_a_process_group(rel, function):
    """Ending ``flock`` alone would free the checkout while ansible goes on."""
    module = ast.parse((_SLM / rel).read_text(encoding="utf-8"))
    (found,) = [node for node in ast.walk(module) if isinstance(node, ast.AsyncFunctionDef) and node.name == function]
    code = ast.unparse(found)
    assert "start_new_session=True" in code
    assert "process_group=True" in code or "_handle_playbook_timeout(" in code


def test_a_deployed_copy_without_git_needs_no_lock(tmp_path):
    assert tree.reader_argv(tmp_path / "a" / "ansible", ["ansible-playbook"]) == ["ansible-playbook"]


# --- a playbook started by hand -----------------------------------------------------------


def _sync_script(root: Path, *state: str, wait: str = "20", ref: str = "main") -> subprocess.CompletedProcess:
    env = {**isolated_git_env(), "SLM_CODE_TREE_UPDATE_WAIT_S": wait}
    return subprocess.run(["bash", str(_SCRIPT), str(root), ref, *state], capture_output=True, text=True, env=env)


def test_by_hand_the_script_syncs_the_branch_even_after_a_rollback(checkout):
    _git(checkout, "checkout", "-q", "--detach")
    (checkout / "file").write_text("edited", encoding="utf-8")
    tree.record_sync(checkout, "an earlier failure")
    done = _sync_script(checkout)
    assert done.returncode == 0, done.stderr
    assert _git(checkout, "rev-parse", "HEAD") == _git(checkout, "rev-parse", "origin/main")
    assert _git(checkout, "branch", "--show-current") == "main"
    assert (checkout / "file").read_text(encoding="utf-8") == "two"
    assert tree.last_failure(checkout) is None and _free(checkout)


@pytest.mark.parametrize(("state", "code"), [("done", 0), ("failed", 1)])
def test_a_run_of_the_slm_is_told_the_result_and_the_checkout_stays(checkout, state, code):
    before = _git(checkout, "rev-parse", "HEAD")
    assert _sync_script(checkout, state).returncode == code
    assert _git(checkout, "rev-parse", "HEAD") == before


def test_a_run_of_the_slm_can_deploy_another_branch_without_a_file_changing(checkout):
    origin = checkout.parent.parent / "origin"
    _git(checkout, "branch", "release", "HEAD")
    _git(origin, "checkout", "-q", "-b", "release")
    newest = _commit(origin, "three")
    _git(checkout, "fetch", "-q", "origin")
    done = _sync_script(checkout, "done", ref="release")
    assert done.returncode == 0, done.stderr
    assert _git(checkout, "rev-parse", "release") == newest
    assert _git(checkout, "branch", "--show-current") == "main"
    assert (checkout / "file").read_text(encoding="utf-8") == "one"
    assert _sync_script(checkout, "done", ref="absent").returncode == 1


def test_by_hand_a_checkout_in_use_is_left_alone(checkout):
    before = _git(checkout, "rev-parse", "HEAD")
    with open(tree.lock_path(checkout), "w", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_SH)
        done = _sync_script(checkout, wait="0")
    assert done.returncode == tree.TREE_BUSY_EXIT and "still using" in done.stderr
    assert _git(checkout, "rev-parse", "HEAD") == before


@contextmanager
def _hand_started(root: Path, folder: Path, calls: int = 1):
    """A playbook started by hand that syncs *calls* times and then waits; yields the exit code of each sync."""
    playbook = folder / "ansible-playbook"
    sync = f"bash {_SCRIPT} {root} main >&2; echo rc=$?\n"
    playbook.write_text(sync * calls + "read -r _\n", encoding="utf-8")
    env = {**isolated_git_env(), "SLM_CODE_TREE_UPDATE_WAIT_S": "5"}
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE}
    run = subprocess.Popen(["bash", str(playbook)], **pipes, text=True, env=env)
    try:
        yield [run.stdout.readline().strip() for _ in range(calls)]
    finally:
        run.stdin.close()
        run.wait(timeout=10)
        run.stdout.close()


def _shared_within(root: Path, seconds: float) -> bool:
    """Whether the lock comes to be held shared: the holder starts in the background."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _free(root) and _free(root, fcntl.LOCK_SH):
            return True
        time.sleep(0.05)
    return False


def test_by_hand_the_lock_stays_shared_until_the_playbook_ends(checkout, tmp_path):
    with _hand_started(checkout, tmp_path) as synced:
        assert synced == ["rc=0"] and _shared_within(checkout, 5)
        time.sleep(0.5)
        assert not _free(checkout)
    assert _free_within(checkout, 10)


def test_by_hand_a_second_sync_of_one_run_does_not_wait_for_the_first(checkout, tmp_path):
    """``deploy-full.yml`` imports the sync twice."""
    with _hand_started(checkout, tmp_path, calls=2) as synced:
        assert synced == ["rc=0", "rc=0"]
    assert _free_within(checkout, 10)


def test_by_hand_a_failed_sync_still_holds_the_checkout_and_is_told_to_later_runs(checkout, tmp_path):
    """Offline, the playbook goes on with the code that is there."""
    _git(checkout, "remote", "set-url", "origin", str(tmp_path / "gone"))
    with _hand_started(checkout, tmp_path, calls=2) as synced:
        assert synced == ["rc=1", "rc=1"] and _shared_within(checkout, 5)
        assert "by hand" in tree.last_failure(checkout)


def test_a_sync_step_inside_a_run_that_holds_the_checkout_does_not_wait_for_itself(checkout, tmp_path):
    """A run through ``reader_argv`` alone tells its playbook nothing about the lock."""
    playbook = tmp_path / "ansible-playbook"
    playbook.write_text(f"#!/bin/bash\nbash {_SCRIPT} {checkout} main\necho rc=$?\n", encoding="utf-8")
    playbook.chmod(0o755)
    tree.record_sync(checkout, None)  # as after any sync by the SLM
    env = {**isolated_git_env(), "SLM_CODE_TREE_UPDATE_WAIT_S": "1"}
    argv = tree.reader_argv(_ansible(checkout), [str(playbook)])
    done = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=30)
    assert "rc=0" in done.stdout.splitlines(), done.stderr


def test_by_hand_a_missing_checkout_is_named(tmp_path):
    done = _sync_script(tmp_path / "gone")
    assert done.returncode == 1 and "install.sh" in done.stderr


_SYNCING = ("update-all-nodes.yml", "provision-fleet-roles.yml", "pre-flight-code-sync.yml")


@pytest.mark.parametrize("name", _SYNCING)
def test_a_playbook_syncs_only_through_the_script(name):
    plays = yaml.safe_load((_SLM / "ansible" / "playbooks" / name).read_text(encoding="utf-8"))
    tasks = [task for play in plays for task in play.get("tasks", [])]
    assert not [task["name"] for task in tasks if "git" in task or "ansible.builtin.git" in task]
    (sync,) = [task for task in tasks if "Sync" in task["name"] and "GitHub" in task["name"]]
    script = sync["ansible.builtin.script"]
    assert "/scripts/sync_code_tree.sh" in script["cmd"] and "code_source_sync | default('')" in script["cmd"]


@pytest.mark.parametrize("name", _SYNCING)
def test_a_playbook_does_not_go_on_beside_another_run(name):
    """Being offline may be ignored; a checkout that another run can change may not."""
    plays = yaml.safe_load((_SLM / "ansible" / "playbooks" / name).read_text(encoding="utf-8"))
    tasks = [task for play in plays for task in play.get("tasks", [])]
    (sync,) = [task for task in tasks if "ansible.builtin.script" in task]
    aborts = [task for task in tasks if "ansible.builtin.fail" in task and "== 75" in str(task.get("when"))]
    assert aborts or not sync.get("ignore_errors")
