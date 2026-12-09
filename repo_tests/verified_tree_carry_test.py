# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A push to main whose tree a green stack run verified carries that verdict (#22979); anything else runs in full.

Drives the real `find_verified_run.sh` against a real git repository and a fake `gh`, and the real `verdict.sh`
for the carried branch. Fail closed is the contract: every unreadable fact must leave the source run empty.
"""

import json
import os
import subprocess

import yaml
from repo_tests._gate_verdict_driver import run_verdict
from repo_tests._paths import repo_root

from autobot_shared.paths import scrubbed_git_env

SCRIPT = repo_root() / ".github" / "actions" / "verified-tree" / "find_verified_run.sh"
CI = repo_root() / ".github" / "workflows" / "ci.yml"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(repo, *args):
    env = scrubbed_git_env({**os.environ, **GIT_ENV})
    return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True).stdout.strip()


def _commit(repo, name):
    (repo / name).write_text(name, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _landing(tmp_path):
    """main M0; a stack branch with two commits S1, S2 on top; main then lands copies M1 (tree of S1), M2 (tree of S2)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    m0 = _commit(repo, "base")
    _git(repo, "checkout", "-q", "-b", "stack/1")
    s1, s2 = _commit(repo, "a"), _commit(repo, "b")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--ff-only", s2)
    _git(repo, "reset", "-q", "--hard", m0)
    _git(repo, "checkout", "-q", s1, "--", ".")
    m1 = _git(repo, "commit-tree", _git(repo, "write-tree"), "-p", m0, "-m", "m1")
    _git(repo, "update-ref", "refs/heads/main", m1)
    _git(repo, "reset", "-q", "--hard", m1)
    _git(repo, "checkout", "-q", s2, "--", ".")
    m2 = _git(repo, "commit-tree", _git(repo, "write-tree"), "-p", m1, "-m", "m2")
    return repo, {"m0": m0, "s1": s1, "s2": s2, "m1": m1, "m2": m2}


def _fake_gh(tmp_path, runs):
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(exist_ok=True)
    gh.write_text(
        '#!/usr/bin/env bash\n[ -z "$FAKE_GH_FAIL" ] || exit 1\n'
        'while [ $# -gt 0 ]; do [ "$1" = --jq ] && f="$2"; shift; done\n'
        f'jq -r "$f" {tmp_path / "runs.json"}\n',
        encoding="utf-8",
    )
    gh.chmod(0o755)


def _run(tmp_path, repo, sha, runs, event="push", ref="refs/heads/main", fail=False):
    _fake_gh(tmp_path, runs)
    out = tmp_path / "out"
    out.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
        "EVENT_NAME": event,
        "REF": ref,
        "SHA": sha,
        "REPO": "o/r",
        "GITHUB_OUTPUT": str(out),
        **GIT_ENV,
        **({"FAKE_GH_FAIL": "1"} if fail else {}),
    }
    proc = subprocess.run(["bash", str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, "the lookup must never fail the job"
    return out.read_text(encoding="utf-8").strip()


def _stack_run(sha, conclusion="success", run_id=111):
    return {"id": run_id, "head_sha": sha, "head_branch": "stack/1", "conclusion": conclusion}


def test_tree_equal_to_the_stack_tip_carries_the_source_run(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])]) == "source-run=111"


def test_an_intermediate_commit_of_the_landing_is_covered_by_the_tip(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m1"], [_stack_run(c["s2"])]) == "source-run=111"


def test_no_matching_tree_runs_everything(tmp_path):
    repo, c = _landing(tmp_path)
    other = _commit(repo, "unrelated")
    assert _run(tmp_path, repo, other, [_stack_run(c["s2"])]) == "source-run="


def test_a_failed_or_cancelled_source_run_runs_everything(tmp_path):
    repo, c = _landing(tmp_path)
    for conclusion in ("failure", "cancelled"):
        assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"], conclusion)]) == "source-run="


def test_a_run_api_error_runs_everything(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], fail=True) == "source-run="


def test_an_unreadable_tree_runs_everything(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, "0" * 40, [_stack_run(c["s2"])]) == "source-run="


def test_a_run_not_on_a_stack_branch_is_never_a_source(tmp_path):
    repo, c = _landing(tmp_path)
    run = {**_stack_run(c["s2"]), "head_branch": "issue-1-feature"}
    assert _run(tmp_path, repo, c["m2"], [run]) == "source-run="


def test_only_a_push_to_main_looks_up_a_source(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], event="workflow_dispatch") == "source-run="
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], ref="refs/heads/release") == "source-run="


def test_a_gate_carries_success_naming_the_source_run_on_a_push():
    rc, out = run_verdict(GATE_EVENT="push", GATE_CARRIED_RUN="48254484667", GATE_WORK_OK="false")
    assert rc == 0 and "carried from green stack run 48254484667" in out


def test_a_gate_without_a_carried_run_judges_its_own_work():
    rc, _ = run_verdict(GATE_EVENT="push", GATE_CARRIED_RUN="", GATE_WORK_OK="false")
    assert rc == 1


def test_a_carried_run_is_ignored_off_push_and_must_be_numeric():
    assert run_verdict(GATE_EVENT="pull_request", GATE_CARRIED_RUN="1", GATE_WORK_OK="false")[0] == 1
    assert run_verdict(GATE_EVENT="push", GATE_CARRIED_RUN="x;y", GATE_WORK_OK="false")[0] == 1


def test_detection_failure_still_fails_a_carried_gate():
    rc, _ = run_verdict(GATE_EVENT="push", GATE_CARRIED_RUN="1", GATE_CHANGES_RESULT="failure")
    assert rc == 1


def test_ci_wires_the_lookup_and_every_gate_passes_the_carried_run():
    """Release promotes a main SHA whose required contexts are green: a carried gate is that success."""
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    carry = [s for s in jobs["changes"]["steps"] if s.get("id") == "carry"]
    assert carry and "refs/heads/main" in carry[0]["if"] and "push" in carry[0]["if"]
    assert "steps.carry.outputs.source-run" in jobs["changes"]["outputs"]["ready"]
    gates = [s for j in jobs.values() for s in j.get("steps", []) if "gate-verdict" in s.get("uses", "")]
    assert len(gates) >= 9
    assert all(g["with"]["carried-run"] == "${{ needs.changes.outputs.carried_run }}" for g in gates)
