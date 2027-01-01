# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The git probe must scrub by construction, not by remembering to (#15783).

The contrast that matters here is not scrubbed-vs-unscrubbed output — it is
that there exists **no** call shape which inherits the ambient environment.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autobot_shared import git_probe
from autobot_shared.git_probe import run_git, start_git
from autobot_shared.paths import AMBIENT_GIT_VARS, GIT_IDENTITY_VARS


def _init_repo(root, monkeypatch=None) -> None:
    from autobot_shared.paths import scrubbed_git_env

    env = {
        **scrubbed_git_env(),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    subprocess.run(["git", "init", "-q", str(root)], check=True, env=env)
    (root / "tracked.txt").write_text("committed\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "seed"], check=True, env=env)


def _capture_popen(monkeypatch) -> dict:
    """Stand in for the spawn and record the argv and env it was handed (the spawn is ``Popen``, #23263)."""
    captured: dict = {}

    class _Popen:
        returncode, pid = 0, 0

        def __init__(self, argv, **kwargs):
            captured["argv"], captured["env"] = argv, kwargs["env"]

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def communicate(self, _input=None, timeout=None):
            return "", ""

    monkeypatch.setattr(git_probe.subprocess, "Popen", _Popen)
    return captured


def test_run_git_answers_about_cwd_not_an_inherited_git_dir(tmp_path, monkeypatch):
    """The regression the whole family is made of: -C/cwd must win."""
    _init_repo(tmp_path)
    elsewhere = tmp_path.parent / "elsewhere_run"
    elsewhere.mkdir()
    _init_repo(elsewhere)
    (elsewhere / "dirty.txt").write_text("noise\n", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))

    result = run_git(["status", "--porcelain"], cwd=tmp_path)

    assert result.returncode == 0
    assert result.stdout == "", f"probe answered about the wrong repository: {result.stdout!r}"


def test_argv_excludes_git_itself(tmp_path):
    _init_repo(tmp_path)

    assert run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=tmp_path).returncode == 0


def test_env_is_refused_rather_than_silently_losing_to_the_scrub():
    """A caller passing env= is making the mistake this module removes."""
    with pytest.raises(TypeError, match="#15783"):
        run_git(["--version"], env={})


@pytest.mark.asyncio
async def test_start_git_refuses_env_too():
    with pytest.raises(TypeError, match="#15783"):
        await start_git("--version", env={})


@pytest.mark.asyncio
async def test_start_git_answers_about_the_repository_it_was_given(tmp_path, monkeypatch):
    _init_repo(tmp_path)
    elsewhere = tmp_path.parent / "elsewhere_async"
    elsewhere.mkdir()
    _init_repo(elsewhere)
    await asyncio.to_thread((elsewhere / "dirty.txt").write_text, "noise\n", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))

    proc = await start_git("-C", str(tmp_path), "status", "--porcelain")
    stdout, _ = await proc.communicate()

    assert proc.returncode == 0
    assert stdout.decode() == "", "async probe answered about the wrong repository"


def test_the_child_environment_is_asserted_directly(monkeypatch):
    """Inspect the env actually handed to the child, not a proxy for it.

    `git --version` reads no repository state, so it succeeds whether or not
    the scrub happened -- a regression that forwarded the whole environment
    would pass a test that only checked the exit code. Capturing the `env=`
    argument is the property the guard actually promises (#15783 review).
    """
    for name in (*AMBIENT_GIT_VARS, "GIT_SSH_COMMAND", "GIT_CONFIG_COUNT", "GIT_NAMESPACE"):
        monkeypatch.setenv(name, "should-not-survive")
    captured = _capture_popen(monkeypatch)
    run_git(["status"])

    leaked = [name for name in captured["env"] if name.startswith("GIT_") and name not in GIT_IDENTITY_VARS]
    assert leaked == [], f"these reached the child: {leaked}"
    assert captured["argv"][0] == "git"
    assert "PATH" in captured["env"], "the non-git environment must survive"


def test_the_strict_scrub_keeps_an_env_supplied_commit_identity_and_only_that(monkeypatch):
    """The contrast: identity is the one GIT_ family the strict scrub keeps, a commit's author is data (#16218)."""
    for name in GIT_IDENTITY_VARS:
        monkeypatch.setenv(name, f"kept-{name}")
    monkeypatch.setenv("GIT_SSH_COMMAND", "should-not-survive")
    captured = _capture_popen(monkeypatch)
    run_git(["commit", "-m", "x"])

    assert all(captured["env"].get(name) == f"kept-{name}" for name in GIT_IDENTITY_VARS)
    assert "GIT_SSH_COMMAND" not in captured["env"]
    assert GIT_IDENTITY_VARS == {  # pinned by name: widening the kept set is a reviewed change, never a side effect
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_AUTHOR_DATE",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_COMMITTER_DATE",
    }


def test_the_ambient_scrub_is_still_reachable_and_narrower(monkeypatch):
    """The contrast: strict=False keeps GIT_ names that are not ambient.

    Without this the strict default could be a no-op difference and the test
    above would still pass.
    """
    monkeypatch.setenv("GIT_DIR", "/should-not-survive")
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -o Foo=bar")
    captured = _capture_popen(monkeypatch)
    run_git(["status"], strict=False)

    assert "GIT_DIR" not in captured["env"], "the ambient scrub still applies"
    assert captured["env"].get("GIT_SSH_COMMAND") == "ssh -o Foo=bar"


def test_git_still_runs_under_the_strict_environment():
    """The behavioural half: stripping every non-identity GIT_ name does not break git."""
    result = run_git(["--version"])

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("git version")


def _alive(pid: int) -> bool:
    """Running, not merely a zombie waiting for its new parent to reap it."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _fake_git_with_a_lingering_child(tmp_path, monkeypatch) -> Path:
    """A ``git`` on PATH that starts a long child (a hook stand-in), records its pid, then waits on it."""
    pidfile, bindir = tmp_path / "child.pid", tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "git"
    script.write_text(f'#!/bin/sh\nsleep 60 &\necho $! > "{pidfile}"\nwait\n', encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return pidfile


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc for the child's state")
def test_a_timeout_ends_the_children_git_started_not_only_git(tmp_path, monkeypatch):
    """#23263: ``subprocess.run`` killed only git; a hook git started outlived the timeout and kept writing."""
    pidfile = _fake_git_with_a_lingering_child(tmp_path, monkeypatch)

    with pytest.raises(subprocess.TimeoutExpired):
        run_git(["checkout"], timeout=1)

    deadline = time.monotonic() + 5
    while not pidfile.exists() and time.monotonic() < deadline:  # a loaded runner may start the script late
        time.sleep(0.05)
    child = int(pidfile.read_text(encoding="utf-8"))
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(child), "the child git started survived the timeout"


def test_check_and_capture_keep_the_subprocess_run_contract(tmp_path):
    """The contrast: a git that finishes in time returns exactly what ``subprocess.run`` returned."""
    result = run_git(["rev-parse", "--is-inside-work-tree"], cwd=tmp_path)
    assert result.returncode != 0 and result.stdout == "" and "not a git repository" in result.stderr

    with pytest.raises(subprocess.CalledProcessError) as raised:
        run_git(["rev-parse", "--is-inside-work-tree"], cwd=tmp_path, check=True)
    assert raised.value.returncode == result.returncode and raised.value.stderr == result.stderr

    with pytest.raises(ValueError):
        run_git(["--version"], stdout=subprocess.PIPE)
    with pytest.raises(ValueError):
        run_git(["hash-object", "--stdin"], input="x", stdin=subprocess.DEVNULL)


def test_an_interrupt_during_the_wait_stops_the_group_before_it_propagates(monkeypatch):
    """Not only a timeout: any exception while git runs stops its session, as ``subprocess.run`` killed git."""
    stopped = []
    monkeypatch.setattr(git_probe, "stop_process_group", lambda proc: stopped.append(proc.pid))

    def _interrupted(self, *_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(git_probe.subprocess.Popen, "communicate", _interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_git(["--version"])
    assert len(stopped) == 1, "the session was left running after the interrupt"


def test_a_git_group_that_survives_the_kill_is_logged_and_the_timeout_still_arrives(monkeypatch, caplog):
    """The survivor must not replace the ``TimeoutExpired`` the caller handles (#19898)."""
    real_stop = git_probe.stop_process_group

    def _survives(proc):
        real_stop(proc)  # end the real child, then report it as the survivor
        raise git_probe.ProcessGroupSurvivedError(proc.pid)

    def _times_out(self, *_args, **_kwargs):
        raise subprocess.TimeoutExpired(self.args, 1)

    monkeypatch.setattr(git_probe, "stop_process_group", _survives)
    monkeypatch.setattr(git_probe.subprocess.Popen, "communicate", _times_out)
    monkeypatch.setattr(git_probe, "_captured_after_stop", lambda proc, bound: (None, None))
    waits: list[float | None] = []
    monkeypatch.setattr(git_probe.subprocess.Popen, "wait", lambda self, timeout=None: waits.append(timeout))
    with caplog.at_level("ERROR"), pytest.raises(subprocess.TimeoutExpired):
        run_git(["--version"], timeout=1)
    assert any("may still write" in record.getMessage() for record in caplog.records)
    assert waits == [], "a git that cannot be killed must not be waited for without limit"
