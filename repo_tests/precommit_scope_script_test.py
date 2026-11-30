# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/precommit_scope.sh picks the pre-commit scope for every trigger of the gate (#22542)."""

from __future__ import annotations

import subprocess

from repo_tests._paths import repo_root

from autobot_shared.paths import scrubbed_git_env

_SCRIPT = repo_root() / "scripts" / "ci" / "precommit_scope.sh"
_ZEROS = "0" * 40


def _git(cwd, *args: str) -> str:
    env = {**scrubbed_git_env(), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t"}
    env["GIT_COMMITTER_EMAIL"] = "t@t"
    out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _repo(tmp_path) -> str:
    """A repo with one commit; returns that commit's SHA. It has no remote, so nothing is fetchable."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "a").write_text("a", encoding="utf-8")
    _git(tmp_path, "add", "a")
    _git(tmp_path, "commit", "-q", "-m", "one")
    sha = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "a").write_text("b", encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "two")
    return sha


def _scope(tmp_path, **env: str) -> subprocess.CompletedProcess:
    full = {k: v for k, v in scrubbed_git_env().items() if k not in ("IS_PULL_REQUEST", "BASE_SHA", "PUSH_BEFORE_SHA")}
    full.update(env)
    return subprocess.run([str(_SCRIPT)], cwd=tmp_path, env=full, capture_output=True, text=True, check=False)


def test_a_normal_push_checks_the_pushed_range(tmp_path) -> None:
    before = _repo(tmp_path)
    result = _scope(tmp_path, PUSH_BEFORE_SHA=before)
    assert result.stdout.strip() == f"--from-ref {before} --to-ref HEAD", result.stderr


def test_an_all_zero_before_sweeps_everything(tmp_path) -> None:
    _repo(tmp_path)
    assert _scope(tmp_path, PUSH_BEFORE_SHA=_ZEROS).stdout.strip() == "--all-files"


def test_an_empty_before_sweeps_everything(tmp_path) -> None:
    _repo(tmp_path)
    assert _scope(tmp_path, PUSH_BEFORE_SHA="").stdout.strip() == "--all-files"


def test_a_before_that_cannot_be_fetched_sweeps_everything(tmp_path) -> None:
    _repo(tmp_path)
    result = _scope(tmp_path, PUSH_BEFORE_SHA="1" * 40)
    assert result.returncode == 0 and result.stdout.strip() == "--all-files", result.stderr


def test_a_merge_group_checks_the_range_from_its_base_sha(tmp_path) -> None:
    """The workflow feeds merge_group.base_sha through PUSH_BEFORE_SHA, so it takes the pushed-range branch."""
    base = _repo(tmp_path)
    assert _scope(tmp_path, IS_PULL_REQUEST="false", PUSH_BEFORE_SHA=base).stdout.strip() == (
        f"--from-ref {base} --to-ref HEAD"
    )


def test_a_pull_request_checks_from_its_merge_base(tmp_path) -> None:
    base = _repo(tmp_path)
    result = _scope(tmp_path, IS_PULL_REQUEST="true", BASE_SHA=base, PUSH_BEFORE_SHA=_ZEROS)
    assert result.stdout.strip() == f"--from-ref {base} --to-ref HEAD"


def test_schedule_and_dispatch_sweep_everything(tmp_path) -> None:
    _repo(tmp_path)
    assert _scope(tmp_path, IS_PULL_REQUEST="false").stdout.strip() == "--all-files"
