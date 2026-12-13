# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A push to main is releasable only when a green stack run verified its tree (#22979); anything else is not.

No CI runs on a push to main (owner rule 2026-12-09): `release-eligible.yml` reads which stack run tested the pushed
tree and publishes the verdict release promotion reads. Drives the real `find_verified_run.sh` against a real git
repository and a fake `gh`, and the real `publish_release_eligible.sh`. Fail closed is the contract: every unreadable
fact must leave the source run empty, and an empty source run is not releasable.
"""

import json
import subprocess

import yaml
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import isolated_git_env

SCRIPT = repo_root() / ".github" / "actions" / "verified-tree" / "find_verified_run.sh"
RELEASE_ELIGIBLE = repo_root() / ".github" / "workflows" / "release-eligible.yml"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(repo, *args):
    env = isolated_git_env()
    return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True).stdout.strip()


def _commit(repo, name):
    (repo / name).write_text(name, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _landing(tmp_path):
    """main M0; a stack branch with commits S1, S2 on top; main then lands copies M1 (tree of S1), M2 (tree of S2)."""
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
        f'jq -r "$f" {tmp_path}/runs.json\n',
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
        "GITHUB_WORKSPACE": str(repo_root()),  # scripts/lib/retry.sh, as the job's checkout provides it
        "GH_RETRY_BACKOFF_SECONDS": "0",
        **GIT_ENV,
        **({"FAKE_GH_FAIL": "1"} if fail else {}),
    }
    proc = subprocess.run(["bash", str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, "the lookup must never fail the job"
    kv = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").split())
    assert set(kv) == {"source-run", "match"}, "the lookup answers a run and a match, nothing else"
    return kv["source-run"], kv["match"]


def _stack_run(sha, conclusion="success", run_id=111):
    return {"id": run_id, "head_sha": sha, "head_branch": "stack/1", "conclusion": conclusion}


def test_tree_equal_to_the_stack_tip_carries_the_source_run(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])]) == ("111", "tip")


def test_an_intermediate_commit_of_the_landing_carries_but_is_marked_intermediate(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m1"], [_stack_run(c["s2"])]) == ("111", "intermediate")


def test_a_tip_match_further_down_the_list_beats_an_intermediate_match_listed_first(tmp_path):
    repo, c = _landing(tmp_path)
    later_tip = _stack_run(c["s2"], run_id=112)  # contains m1's tree before its tip: intermediate
    exact = _stack_run(c["s1"], run_id=111)  # tested m1's tree as its tip
    assert _run(tmp_path, repo, c["m1"], [later_tip, exact]) == ("111", "tip")
    assert _run(tmp_path, repo, c["m1"], [later_tip]) == ("112", "intermediate")


def test_no_matching_tree_has_no_source_run(tmp_path):
    repo, c = _landing(tmp_path)
    other = _commit(repo, "unrelated")
    assert _run(tmp_path, repo, other, [_stack_run(c["s2"])]) == ("", "")


def test_a_failed_or_cancelled_source_run_is_never_a_source(tmp_path):
    repo, c = _landing(tmp_path)
    for conclusion in ("failure", "cancelled"):
        assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"], conclusion)]) == ("", "")


def test_a_run_api_error_leaves_no_source_run(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], fail=True) == ("", "")


def test_an_unreadable_tree_leaves_no_source_run(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, "0" * 40, [_stack_run(c["s2"])]) == ("", "")


def test_a_run_not_on_a_stack_branch_is_never_a_source(tmp_path):
    repo, c = _landing(tmp_path)
    run = {**_stack_run(c["s2"]), "head_branch": "issue-1-feature"}
    assert _run(tmp_path, repo, c["m2"], [run]) == ("", "")


def test_only_a_push_to_main_looks_up_a_source(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], event="workflow_dispatch") == ("", "")
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], ref="refs/heads/release") == ("", "")


PUBLISH = repo_root() / ".github" / "actions" / "verified-tree" / "publish_release_eligible.sh"


def _publish(tmp_path, **env):
    """Run the publisher against a fake `gh` that records its arguments; return (state, description)."""
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(exist_ok=True)
    gh.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$@" > {tmp_path / "args"}\n', encoding="utf-8")
    gh.chmod(0o755)
    base = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "REPO": "o/r", "SHA": "a" * 40}
    base |= {"GITHUB_WORKSPACE": str(repo_root()), "GH_RETRY_BACKOFF_SECONDS": "0"}
    subprocess.run(["bash", str(PUBLISH)], env={**base, **env}, capture_output=True, check=True)
    args = (tmp_path / "args").read_text(encoding="utf-8").split("\n")
    assert "context=release-eligible" in args and f"repos/o/r/statuses/{'a' * 40}" in args
    return [a.split("=", 1)[1] for a in args if a.startswith(("state=", "description="))]


def test_a_tip_match_publishes_release_eligible_success(tmp_path):
    state, desc = _publish(tmp_path, CARRIED_RUN="7", CARRIED_MATCH="tip")
    assert (state, desc) == ("success", "tree verified by stack run 7")


def test_an_intermediate_match_publishes_release_eligible_failure(tmp_path):
    state, desc = _publish(tmp_path, CARRIED_RUN="7", CARRIED_MATCH="intermediate")
    assert (state, desc) == ("failure", "intermediate of stack run 7: tree not tested on its own")


def test_a_carried_run_with_no_known_match_fails_closed(tmp_path):
    assert _publish(tmp_path, CARRIED_RUN="7", CARRIED_MATCH="")[0] == "failure"


def test_a_run_with_no_verified_tree_is_not_releasable(tmp_path):
    assert _publish(tmp_path) == ["failure", "no green stack run verified this tree: not releasable"]


def test_ci_runs_no_release_eligible_job_and_has_no_push_trigger():
    doc = yaml.safe_load((repo_root() / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert "release-eligible" not in doc["jobs"]
    assert "push" not in (doc.get(True) or doc.get("on"))
    assert not [j for j in doc["jobs"].values() if "carried" in str(j.get("with", "")) + str(j.get("outputs", ""))]


def test_release_eligible_is_the_one_job_with_statuses_write_and_runs_on_a_push_to_main():
    doc = yaml.safe_load(RELEASE_ELIGIBLE.read_text(encoding="utf-8"))
    assert "statuses" not in (doc.get("permissions") or {}), "never workflow-wide"
    assert (doc.get(True) or doc.get("on"))["push"] == {"branches": ["main"]}
    job = doc["jobs"]["release-eligible"]
    assert job["permissions"]["statuses"] == "write"
    steps = job["steps"]
    carry = next(s for s in steps if s.get("id") == "carry")
    assert carry["uses"] == "./.github/actions/verified-tree"
    publish = next(s for s in steps if "publish_release_eligible.sh" in str(s.get("run", "")))
    assert publish["env"]["CARRIED_RUN"] == "${{ steps.carry.outputs.source-run }}"
    assert publish["env"]["CARRIED_MATCH"] == "${{ steps.carry.outputs.match }}"
    assert not [s for s in steps if "pytest" in str(s.get("run", ""))], "bookkeeping, not CI: it runs no test"
