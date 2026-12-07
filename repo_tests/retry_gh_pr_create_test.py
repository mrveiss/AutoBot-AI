# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/lib/retry.sh: retry_gh_pr_create reads "already exists" as success and re-applies labels (#22828)."""

from __future__ import annotations

import subprocess

from repo_tests._paths import repo_root

_LIB = repo_root() / "scripts" / "lib" / "retry.sh"
_URL = "https://example.test/pull/9"
_EXISTS = 'a pull request for branch "feat" into branch "main" already exists:'
_ARGS = "--base main --label alpha --label=beta --milestone M1 --title t --body b"


def _fake_gh(tmp_path, creates: list[str], view_fails: bool = False, default_branch: str = "main") -> None:
    """A `gh` on PATH: the n-th `pr create` exits 1 printing creates[n] on stderr; `pr list` prints the open pull
    request of the requested base (number 9) and nothing for any other base."""
    (tmp_path / "creates").write_text("\n".join(creates) + "\n", encoding="utf-8")
    view = "exit 1" if view_fails else f'case "$*" in *"--base main"*) echo "9 {_URL}" ;; esac'
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(
        f"""#!/bin/bash
echo "$*" >> {tmp_path}/calls
case "$1 $2" in
  "pr create") n=$(grep -c '^pr create' {tmp_path}/calls); sed -n "${{n}}p" {tmp_path}/creates >&2; exit 1 ;;
  "pr list") {view} ;;
  "pr edit") exit 0 ;;
  "repo view") [ -n "{default_branch}" ] && echo "{default_branch}" || exit 1 ;;
esac
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)


def _run(tmp_path, creates: list[str], view_fails: bool = False) -> tuple[subprocess.CompletedProcess, list[str]]:
    _fake_gh(tmp_path, creates, view_fails)
    script = f'source "{_LIB}"; rc=0; retry_gh_pr_create feat {_ARGS} || rc=$?; exit $rc'
    env = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "GH_RETRY_ATTEMPTS": "3", "GH_RETRY_BACKOFF_SECONDS": "0"}
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=tmp_path, env=env, check=False)
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    return done, calls


def test_a_lost_attempt_then_already_exists_succeeds_prints_the_url_and_reapplies_the_labels(tmp_path) -> None:
    done, calls = _run(tmp_path, ["HTTP 502 Bad Gateway", _EXISTS])
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == _URL
    assert "already exists (created earlier or by this call's lost attempt)" in done.stderr
    assert "pr edit 9 --add-label alpha --add-label beta --milestone M1" in calls
    assert sum(c.startswith("pr create") for c in calls) == 2


def test_already_exists_with_a_failing_pr_view_keeps_the_failure(tmp_path) -> None:
    done, calls = _run(tmp_path, [_EXISTS], view_fails=True)
    assert done.returncode != 0
    assert "already exists" in done.stderr
    assert not any(c.startswith("pr edit") for c in calls), calls


def test_a_pull_request_of_the_same_head_into_another_base_is_not_taken_for_this_one(tmp_path) -> None:
    """Contrast: the lookup carries the requested base; only another base has a pull request, so recovery fails."""
    _fake_gh(tmp_path, [_EXISTS])
    script = f'source "{_LIB}"; rc=0; retry_gh_pr_create feat --base release --label a --title t || rc=$?; exit $rc'
    env = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "GH_RETRY_ATTEMPTS": "1", "GH_RETRY_BACKOFF_SECONDS": "0"}
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=tmp_path, env=env, check=False)
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert done.returncode != 0
    assert "already exists" in done.stderr
    assert any(c.startswith("pr list --head feat --base release") for c in calls), calls
    assert not any(c.startswith("pr edit") for c in calls), calls


def test_a_non_transient_failure_returns_non_zero_after_one_attempt(tmp_path) -> None:
    done, calls = _run(tmp_path, ["fatal: the base branch does not exist"])
    assert done.returncode != 0
    assert "base branch does not exist" in done.stderr
    assert [c.split()[1] for c in calls] == ["create"], calls


def _run_no_base(tmp_path, default_branch: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    _fake_gh(tmp_path, [_EXISTS], default_branch=default_branch)
    script = f'source "{_LIB}"; rc=0; retry_gh_pr_create feat --label a --title t || rc=$?; exit $rc'
    env = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "GH_RETRY_ATTEMPTS": "1", "GH_RETRY_BACKOFF_SECONDS": "0"}
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=tmp_path, env=env, check=False)
    return done, (tmp_path / "calls").read_text(encoding="utf-8").splitlines()


def test_without_a_base_the_repository_default_is_resolved_and_a_pull_request_into_it_is_taken(tmp_path) -> None:
    done, calls = _run_no_base(tmp_path, "main")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == _URL
    assert any(c.startswith("repo view") for c in calls), calls
    assert any(c.startswith("pr list --head feat --base main") for c in calls), calls


def test_without_a_base_a_same_head_pull_request_on_a_non_default_base_is_not_taken(tmp_path) -> None:
    """Contrast: the default is `trunk`, only a `main` pull request exists, so recovery must fail."""
    done, calls = _run_no_base(tmp_path, "trunk")
    assert done.returncode != 0
    assert "already exists" in done.stderr
    assert any(c.startswith("pr list --head feat --base trunk") for c in calls), calls
    assert not any(c.startswith("pr edit") for c in calls), calls


def test_without_a_base_an_unresolvable_default_returns_the_create_failure(tmp_path) -> None:
    done, calls = _run_no_base(tmp_path, "")
    assert done.returncode != 0
    assert "already exists" in done.stderr
    assert not any(c.startswith(("pr list", "pr edit")) for c in calls), calls
