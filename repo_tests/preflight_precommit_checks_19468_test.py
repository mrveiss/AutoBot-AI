# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Preflight feeds the two verify-precommit-config checkers pre-commit's output (#19468).

They were called with no log file and no pipe, so they read stdin: red on every branch, and stuck forever when
stdin was an open socket. These run the shipped functions over a fixture repository with a stand-in
``pre-commit`` and the real checkers.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import git, isolated_git_env

_ROOT = repo_root()
_PREFLIGHT = _ROOT / "scripts" / "pr-preflight.sh"
_LIB = _ROOT / "scripts" / "lib" / "preflight-precommit.sh"
_GATING = "verify-precommit-config (gating hooks)"
_EXECUTED = "verify-precommit-config (hooks executed)"

#: Prints what pre-commit prints: one result line per run, ``Skipped`` for an id named in SKIP.
_STAND_IN = """#!/usr/bin/env bash
if [ "$2" = "--all-files" ]; then
  verdict=Passed
  case ",${SKIP:-}," in *",$3,"*) verdict=Skipped ;; esac
  name=$(grep "^$3=" "$HOOK_NAMES" | cut -d= -f2-)
  printf '%s....%s\\n' "$name" "$verdict"
else
  printf 'SKIP=%s args=%s\\n' "$SKIP" "$*" >>"$SWEEP_CALLS"
  printf '%s\\n' "${SWEEP_OUTPUT-a hook....Passed}"
  exit "${SWEEP_RC:-0}"
fi
"""


def _function(name: str) -> str:
    """The shipped definition of the preflight function *name*, lifted whole."""
    match = re.search(
        rf"^{name}\(\) \{{(?:[^\n]*\}}$|\n(?:.*\n)*?\}}$)", _PREFLIGHT.read_text(encoding="utf-8"), re.MULTILINE
    )
    assert match, f"{name}() is no longer in pr-preflight.sh -- move this test with it"
    return match.group(0)


def _hook_names() -> str:
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    return "".join(
        f"{hook['id']}={hook.get('name', hook['id'])}\n" for repo in config["repos"] for hook in repo["hooks"]
    )


@pytest.fixture
def box(tmp_path: Path) -> Path:
    """A repository with the real checkers linked in, and a stand-in pre-commit beside it."""
    repo, tools = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    tools.mkdir()
    (repo / "pipeline-scripts").symlink_to(_ROOT / "pipeline-scripts")
    (repo / "file.txt").write_text("one\n", encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", "file.txt")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "one")
    (tools / "pre-commit").write_text(_STAND_IN, encoding="utf-8")
    (tools / "pre-commit").chmod(0o700)
    (tmp_path / "names").write_text(_hook_names(), encoding="utf-8")
    return tmp_path


def _preflight(box: Path, **env: str) -> str:
    reporters = "\n".join(
        _function(name) for name in ("pass", "fail", "note", "skip_gate", "selected", "skip_check", "require_check")
    )
    script = (
        f'set -uo pipefail\nPY="{sys.executable}" BASE=HEAD FAILED=0 SKIPPED=0 FULL=0 ONLY=""\n'
        f'CHANGED=() UNSELECTED=()\n{reporters}\nsource "{_LIB}"\npreflight_precommit_checks\n'
        'echo "FAILED=$FAILED SKIPPED=$SKIPPED"\n'
    )
    base = {k: v for k, v in isolated_git_env().items() if k != "SKIP"}
    base.update(
        PATH=f"{box / 'bin'}{os.pathsep}{os.environ['PATH']}",
        HOOK_NAMES=str(box / "names"),
        SWEEP_CALLS=str(box / "calls"),
        **env,
    )
    done = subprocess.run(
        ["bash", "-c", script], cwd=box / "repo", env=base, capture_output=True, text=True, check=True
    )
    return done.stdout


def test_a_clean_branch_shows_both_checks_ok(box: Path) -> None:
    out = _preflight(box)

    assert f"ok    {_GATING}" in out
    assert f"ok    {_EXECUTED}" in out
    assert "FAILED=0 SKIPPED=0" in out
    assert "--from-ref" in (box / "calls").read_text(encoding="utf-8")


def test_a_skipped_gating_hook_fails_the_gating_check(box: Path) -> None:
    out = _preflight(box, SKIP="no-root-clutter")

    assert f"FAIL  {_GATING}" in out
    assert "no-root-clutter: reported Skipped" in out


def test_a_sweep_that_printed_nothing_fails_the_executed_check(box: Path) -> None:
    assert f"FAIL  {_EXECUTED}" in _preflight(box, SWEEP_OUTPUT="")


def test_a_finding_in_the_sweep_is_not_reported_as_clean(box: Path) -> None:
    out = _preflight(box, SWEEP_OUTPUT="a hook....Failed", SWEEP_RC="1")

    assert "FAIL  verify-precommit-config (findings)" in out
    assert "a hook....Failed" in out


def test_uncommitted_work_means_the_sweep_is_reported_as_not_run(box: Path) -> None:
    (box / "repo" / "file.txt").write_text("two\n", encoding="utf-8")

    out = _preflight(box)

    assert f"{_EXECUTED} -- uncommitted changes" in out
    assert f"ok    {_EXECUTED}" not in out and "SKIPPED=1" in out
    assert not (box / "calls").exists()


def test_a_check_cannot_read_the_callers_stdin() -> None:
    """The invocation itself is what keeps a check from waiting on an open socket."""
    assert '"$@" </dev/null >"$log"' in _function("require_check")


def test_the_sweep_skips_what_the_ci_gate_skips() -> None:
    workflow = (_ROOT / ".github" / "workflows" / "_gate-precommit.yml").read_text(encoding="utf-8")
    listed = re.search(r"^ +SKIP: (regen\S+)$", workflow, re.MULTILINE)
    added = re.search(r'SKIP="\$SKIP,([^"]+)"', workflow)
    local = re.search(r'^PREFLIGHT_SWEEP_SKIP="([^"]+)"$', _LIB.read_text(encoding="utf-8"), re.MULTILINE)

    assert listed and added and local, "one of the three lists is no longer where this test reads it"
    assert local.group(1) == f"{listed.group(1)},{added.group(1)}"
