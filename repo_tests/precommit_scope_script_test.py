# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/precommit_scope.sh picks the pre-commit scope for every trigger of the gate (#22542)."""

from __future__ import annotations

import subprocess

from repo_tests._paths import repo_root

from autobot_shared.isolated_git import git, isolated_git_env, make_repo

_SCRIPT = repo_root() / "scripts" / "ci" / "precommit_scope.sh"
_ZEROS = "0" * 40


def _repo(tmp_path) -> str:
    """A repo with two commits; returns the first commit's SHA. It has no remote, so nothing is fetchable."""
    make_repo(tmp_path)
    (tmp_path / "a").write_text("a", encoding="utf-8")
    git(tmp_path, "add", "a")
    git(tmp_path, "commit", "-q", "-m", "one")
    sha = git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    (tmp_path / "a").write_text("b", encoding="utf-8")
    git(tmp_path, "commit", "-qam", "two")
    return sha


def _scope(tmp_path, **env: str) -> subprocess.CompletedProcess:
    full = {k: v for k, v in isolated_git_env().items() if k not in ("IS_PULL_REQUEST", "BASE_SHA", "PUSH_BEFORE_SHA")}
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


def test_a_before_missing_locally_but_fetchable_from_the_remote_is_fetched_and_the_range_printed(tmp_path) -> None:
    """The multi-commit push path: a shallow checkout lacks `before`, so the script must fetch it (#22542)."""
    origin = tmp_path / "origin"
    before = _repo(origin)
    (origin / "a").write_text("c", encoding="utf-8")
    git(origin, "commit", "-qam", "three")
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth=1", f"file://{origin}", str(clone))
    assert git(clone, "cat-file", "-e", f"{before}^{{commit}}", check=False).returncode != 0
    result = _scope(clone, PUSH_BEFORE_SHA=before)
    assert result.stdout.strip() == f"--from-ref {before} --to-ref HEAD", result.stderr
    assert git(clone, "cat-file", "-e", f"{before}^{{commit}}", check=False).returncode == 0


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
