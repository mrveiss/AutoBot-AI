# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A push to main whose tree a green stack run verified carries that verdict (#22979); anything else runs in full.

Drives the real `find_verified_run.sh` against a real git repository and a fake `gh`, and the real `verdict.sh`
for the carried branch. Fail closed is the contract: every unreadable fact must leave the source run empty.
"""

import json
import re
import subprocess

import yaml
from repo_tests._gate_verdict_driver import run_verdict
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import isolated_git_env

SCRIPT = repo_root() / ".github" / "actions" / "verified-tree" / "find_verified_run.sh"
CI = repo_root() / ".github" / "workflows" / "ci.yml"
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


def _fake_gh(tmp_path, runs, equiv=(), jobs=None):
    jobs = [{"name": "coverage-report", "conclusion": "success"}] if jobs is None else jobs
    (tmp_path / "jobs.json").write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
    (tmp_path / "equiv.json").write_text(json.dumps({"workflow_runs": list(equiv)}), encoding="utf-8")
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(exist_ok=True)
    gh.write_text(
        '#!/usr/bin/env bash\n[ -z "$FAKE_GH_FAIL" ] || exit 1\n'
        'while [ $# -gt 0 ]; do [ "$1" = --jq ] && f="$2"\n'
        'case "$1" in *workflows/ci.yml/*) w=runs;; *actions/runs/*/jobs*) w=jobs;; esac\n'
        "shift; done\n"
        f'jq -r "$f" {tmp_path}/${{w:-equiv}}.json\n',
        encoding="utf-8",
    )
    gh.chmod(0o755)


def _run(
    tmp_path,
    repo,
    sha,
    runs,
    event="push",
    ref="refs/heads/main",
    fail=False,
    equiv=None,
    full=False,
    jobs=None,
    base_sensitive=False,
):
    _fake_gh(tmp_path, runs, equiv or (), jobs)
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
        **({"BASE_SENSITIVE": "true"} if base_sensitive else {}),
        **({"EQUIV_WORKFLOW": "coverage.yml", "EQUIV_JOB": "coverage-report"} if equiv is not None else {}),
    }
    proc = subprocess.run(["bash", str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, "the lookup must never fail the job"
    kv = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").split())
    if full:
        return kv["skip"], kv["equivalent-run"]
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


def test_no_matching_tree_runs_everything(tmp_path):
    repo, c = _landing(tmp_path)
    other = _commit(repo, "unrelated")
    assert _run(tmp_path, repo, other, [_stack_run(c["s2"])]) == ("", "")


def test_a_failed_or_cancelled_source_run_runs_everything(tmp_path):
    repo, c = _landing(tmp_path)
    for conclusion in ("failure", "cancelled"):
        assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"], conclusion)]) == ("", "")


def test_a_run_api_error_runs_everything(tmp_path):
    repo, c = _landing(tmp_path)
    assert _run(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], fail=True) == ("", "")


def test_an_unreadable_tree_runs_everything(tmp_path):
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


PUBLISH = repo_root() / ".github" / "actions" / "verified-tree" / "publish_release_eligible.sh"


def _publish(tmp_path, **env):
    """Run the publisher against a fake `gh` that records its arguments; return (state, description)."""
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(exist_ok=True)
    gh.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$@" > {tmp_path / "args"}\n', encoding="utf-8")
    gh.chmod(0o755)
    base = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "REPO": "o/r", "SHA": "a" * 40, "GATES_OK": "true"}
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


def test_a_full_run_is_eligible_only_when_its_gates_are_green(tmp_path):
    assert _publish(tmp_path) == ["success", "full run"]
    assert _publish(tmp_path, GATES_OK="false")[0] == "failure"


def test_a_carried_run_with_no_known_match_fails_closed(tmp_path):
    assert _publish(tmp_path, CARRIED_RUN="7", CARRIED_MATCH="")[0] == "failure"


def test_statuses_write_is_granted_to_the_job_only_never_workflow_wide():
    doc = yaml.safe_load(CI.read_text(encoding="utf-8"))
    assert "statuses" not in (doc.get("permissions") or {})
    assert doc["jobs"]["release-eligible"]["permissions"]["statuses"] == "write"


def _equiv_run(sha, run_id=222, branch="main", event="push"):
    return {"id": run_id, "head_sha": sha, "head_branch": branch, "event": event, "conclusion": "success"}


def _skip(tmp_path, repo, sha, runs, equiv, **kw):
    return _run(tmp_path, repo, sha, runs, equiv=equiv, full=True, **kw)


def test_a_path_light_workflow_skips_an_intermediate_commit_of_a_landing(tmp_path):
    repo, c = _landing(tmp_path)
    assert _skip(tmp_path, repo, c["m1"], [_stack_run(c["s2"])], []) == ("true", "")


def test_a_tip_with_an_equivalent_green_run_of_the_same_workflow_is_skipped(tmp_path):
    repo, c = _landing(tmp_path)
    cov = [_equiv_run(c["m2"])]
    assert _skip(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], cov) == ("true", "222")


def test_a_tip_without_an_equivalent_run_still_runs(tmp_path):
    repo, c = _landing(tmp_path)
    assert _skip(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], []) == ("false", "")
    other = [_equiv_run(c["m1"])]  # a different tree
    assert _skip(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], other) == ("false", "")


def test_a_push_run_on_main_with_a_green_work_job_is_equivalent(tmp_path):
    repo, c = _landing(tmp_path)
    cov = [_equiv_run(c["m2"], event="schedule")]
    assert _skip(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], cov) == ("true", "222")


def test_a_pr_dispatched_run_is_not_equivalent(tmp_path):
    repo, c = _landing(tmp_path)
    for run in (_equiv_run(c["m2"], event="workflow_dispatch"), _equiv_run(c["m2"], branch="stack/1")):
        assert _skip(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], [run]) == ("false", "")


def test_a_base_sensitive_workflow_never_reuses_an_equal_tree_but_still_skips_an_intermediate(tmp_path):
    repo, c = _landing(tmp_path)
    cov = [_equiv_run(c["m2"])]
    runs = [_stack_run(c["s2"])]
    assert _skip(tmp_path, repo, c["m2"], runs, cov, base_sensitive=True) == ("false", "")
    assert _skip(tmp_path, repo, c["m2"], runs, cov, base_sensitive=False) == ("true", "222")
    assert _skip(tmp_path, repo, c["m1"], runs, [], base_sensitive=True) == ("true", "")


def test_a_run_whose_jobs_all_skipped_is_not_equivalent(tmp_path):
    repo, c = _landing(tmp_path)
    cov = [_equiv_run(c["m2"])]
    skipped = [{"name": "coverage-report", "conclusion": "skipped"}, {"name": "verified", "conclusion": "success"}]
    assert _skip(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], cov, jobs=skipped) == ("false", "")
    assert _skip(tmp_path, repo, c["m2"], [_stack_run(c["s2"])], cov, jobs=[]) == ("false", "")


def test_a_lookup_error_runs_the_path_light_workflow(tmp_path):
    repo, c = _landing(tmp_path)
    assert _skip(tmp_path, repo, c["m1"], [_stack_run(c["s2"])], [_equiv_run(c["m1"])], fail=True) == ("false", "")


def test_a_schedule_or_dispatch_is_never_skipped(tmp_path):
    repo, c = _landing(tmp_path)
    cov = [_equiv_run(c["m2"])]
    assert _skip(tmp_path, repo, c["m2"], [], cov, event="schedule", ref="refs/heads/main") == ("false", "")


def test_coverage_and_hermeticity_use_the_one_action_and_never_lose_the_baseline_on_a_lookup_failure():
    for name, job in (("coverage.yml", "coverage-shard"), ("import-hermeticity-sweep.yml", "sweep")):
        doc = yaml.safe_load((repo_root() / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        steps = doc["jobs"]["verified"]["steps"]
        use = next(s for s in steps if s.get("uses") == "./.github/actions/verified-tree")
        assert use["with"]["equivalent-workflow"] == name
        assert use["with"]["equivalent-job"] == job.replace("coverage-shard", "coverage-report")
        assert (use["with"].get("base-sensitive") == "true") == (name == "import-hermeticity-sweep.yml")
        cond = doc["jobs"][job]["if"]
        assert "!cancelled()" in cond and "needs.verified.outputs.skip != 'true'" in cond


def _gates_ok_expr():
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    return jobs["release-eligible"]["steps"][1]["env"]["GATES_OK"]


def _release_eligible_gates():
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    job = jobs["release-eligible"]
    expr = _gates_ok_expr()
    return jobs, job, sorted(set(re.findall(r"needs\.([\w-]+)\.result == 'success'", expr)))


def _calls_gate_verdict(job):
    return any(s.get("uses") == "./.github/actions/gate-verdict" for s in job.get("steps", []))


def test_every_job_in_gates_ok_is_a_gate_verdict_job_that_cannot_skip():
    jobs, job, names = _release_eligible_gates()
    verdict = {n for n, j in jobs.items() if _calls_gate_verdict(j)}
    # short-check runs its own checks, no gate-verdict step; run-security is a reusable-workflow call (#22979)
    not_verdict = {"changes", "frontend-tests", "short-check", "run-security"}
    assert set(names) - not_verdict == verdict, "GATES_OK must list exactly the gate-verdict jobs"
    assert set(names) <= set(job["needs"])
    assert "short-check" in names, "release eligibility must require short-check success"
    for name in set(names) - not_verdict:
        assert jobs[name]["if"].replace(" ", "") == "${{always()}}", f"{name} can skip on a push to main"
    assert "frontend-tests" in names and "frontend-tests" in job["needs"]
    assert "run-security" in names and "run-security" in job["needs"], "a failed security gate must block eligibility"


def test_gates_ok_is_only_and_joined_terms_with_the_frontend_and_security_or_pairs():
    expr = _gates_ok_expr().strip()[3:-2].strip()
    assert "!" not in expr.replace("!=", ""), "no negation"
    assert expr.count("||") == 2
    for gate in ("frontend-tests", "run-security"):
        pair = f"(needs.{gate}.result == 'success' || needs.{gate}.result == 'skipped')"
        assert pair in expr
        expr = expr.replace(pair, f"needs.{gate}.result == 'success'")
    terms = [t.strip() for t in expr.split("&&")]
    assert all(re.fullmatch(r"needs\.[\w-]+\.result == 'success'", t) for t in terms), terms


def _gates_state(tmp_path, results):
    """Evaluate the real GATES_OK expression over `results`, then run the real publisher with it."""
    py = re.sub(r"needs\.([\w-]+)\.result", r"R['\1']", _gates_ok_expr().strip()[3:-2])
    py = py.replace("&&", " and ").replace("||", " or ")
    gates_ok = "true" if eval(py, {"__builtins__": {}}, {"R": results}) else "false"  # the real expression
    return _publish(tmp_path, GATES_OK=gates_ok, **results.get("env", {}))


def _all_success():
    return {n: "success" for n in _release_eligible_gates()[2]}


def test_a_carried_tip_with_frontend_tests_skipped_publishes_success(tmp_path):
    results = {**_all_success(), "frontend-tests": "skipped", "env": {"CARRIED_RUN": "7", "CARRIED_MATCH": "tip"}}
    assert _gates_state(tmp_path, results) == ["success", "tree verified by stack run 7"]


def test_a_full_run_with_frontend_not_applicable_publishes_success(tmp_path):
    assert _gates_state(tmp_path, {**_all_success(), "frontend-tests": "skipped"}) == ["success", "full run"]


def test_a_full_run_with_a_failed_gate_publishes_failure(tmp_path):
    for gate in _release_eligible_gates()[2]:
        assert _gates_state(tmp_path, {**_all_success(), gate: "failure"})[0] == "failure", gate


def test_a_full_run_with_a_failed_security_scan_publishes_failure_but_a_skipped_one_does_not_block(tmp_path):
    assert _gates_state(tmp_path, {**_all_success(), "run-security": "failure"})[0] == "failure"
    assert _gates_state(tmp_path, {**_all_success(), "run-security": "skipped"}) == ["success", "full run"]


def test_a_full_run_with_frontend_tests_failed_publishes_failure(tmp_path):
    assert _gates_state(tmp_path, {**_all_success(), "frontend-tests": "failure"})[0] == "failure"
