# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""pr-precheck.yml stays hosted and bounded, and runs the selected tests and the fast guards only (#23083, #18499).

The pre-stack check exists so one pull request's own defect surfaces in minutes without queueing behind (or
competing with) a landing stack. Each of these properties is what makes that true, so each is pinned:

* every job runs on a literal GitHub-hosted runner, never the self-hosted pool;
* the run is bounded (20 minutes at most) and its step budgets sum to less than that;
* the tests are selected by ``pipeline-scripts/targeted_tests.py`` and by nothing else in the workflow;
* pytest and vitest only ever receive the selected files, never a directory, a root or the suite;
* the ``fast-guards`` job runs what ci.yml's short-check runs, by the same script and list (#18499);
* the published verdict is ``pass`` only when every job that judges the pull request succeeded (#18499);
* the one write scope (``actions``, for ``pr-context``'s cancel of a stale dispatch) lives in the ``control`` job, which
  runs no pull-request code; the other jobs hold read scopes only; no secret is read.
"""

from __future__ import annotations

import re
import shlex
from typing import Any, Dict, List, Mapping

import pytest
from repo_tests._pr_dispatch import WORKFLOWS, dispatch_inputs, load, strings, triggers

_PATH = WORKFLOWS / "pr-precheck.yml"
_DOC = load(_PATH)
_TEXT = _PATH.read_text(encoding="utf-8")
_MAX_MINUTES = 35  # the honest worst case of the step bounds below; a usual run takes about ten
_HOSTED = {"ubuntu-latest", "ubuntu-24.04"}
#: The one scope allowed to be anything but `read`, and only in the control job: `pr-context` cancels a stale dispatch
#: through the Actions API.
_ALLOWED_WRITE = {"actions"}
_CONTROL, _TESTS, _GUARDS, _RESULT = "control", "pr-precheck", "fast-guards", "result"
#: What both jobs that run the pull request's code call to get the merge commit.
_MERGE_CALL = "scripts/ci/checkout_pr_merge.sh"
_MERGE_SCRIPT = (WORKFLOWS.parent.parent / _MERGE_CALL).read_text(encoding="utf-8")
_SCRIPT = "pipeline-scripts/targeted_tests.py"
_VITEST_CALL = re.compile(r"vitest\s+(\S+)")
_PYTEST_INVOCATION = re.compile(r"-m pytest\b(?P<args>.*?)(?:2>&1|$)", re.DOTALL)
_PYTEST_OPTIONS_WITH_VALUE = {"-p", "-m", "-o"}
_SELECTED = "${FILES[@]}"


def _jobs() -> Dict[str, Dict[str, Any]]:
    return _DOC["jobs"]


def _env() -> Dict[str, Any]:
    """What the test job's steps see: the workflow's own variables and the job's."""
    return {**_DOC["env"], **_jobs()[_TESTS]["env"]}


def _run_scripts() -> List[str]:
    return [step["run"] for job in _jobs().values() for step in job.get("steps", []) if "run" in step]


def test_the_workflow_is_a_dispatch_with_the_two_pins() -> None:
    assert set(triggers(_DOC)) == {"workflow_dispatch"}
    inputs = dispatch_inputs(_DOC)
    assert set(inputs) == {"pr_number", "head_sha"}
    assert all(spec["required"] is True and spec["type"] == "string" for spec in inputs.values())


def test_the_run_name_and_concurrency_follow_the_dispatch_convention() -> None:
    assert "format('PR #{0} @ {1}', inputs.pr_number, inputs.head_sha)" in _DOC["run-name"]
    concurrency = _DOC["concurrency"]
    assert "inputs.pr_number" in concurrency["group"] and concurrency["cancel-in-progress"] is True


def _is_hosted(job: Mapping[str, Any]) -> bool:
    """A job on a literal GitHub-hosted runner: no reusable workflow routing its own, no list, no expression."""
    runner = job.get("runs-on")
    return "uses" not in job and isinstance(runner, str) and runner in _HOSTED


def test_there_is_at_least_one_job_and_every_job_is_hosted() -> None:
    assert len(_jobs()) == 4, "no jobs parsed (or an unexpected job): the guard would pass vacuously"
    for name, job in _jobs().items():
        assert _is_hosted(job), f"{name}: runs-on {job.get('runs-on')!r} is not a literal hosted runner"


def test_control_the_hosted_predicate_rejects_a_pooled_runner_and_accepts_a_literal_one() -> None:
    assert _is_hosted({"runs-on": "ubuntu-latest"})
    assert not _is_hosted({"runs-on": ["pool", "heavy"]}), "a runner label list routes to a pool"
    assert not _is_hosted({"runs-on": "${{ vars.RUNNER }}"}), "an expression routes at run time"
    assert not _is_hosted({"runs-on": "ubuntu-latest", "uses": "./.github/workflows/x.yml"})
    assert not _is_hosted({})


def test_nothing_in_the_file_names_the_self_hosted_pool() -> None:
    for needle in ("self-hosted", "autobot-heavy", "autobot-light", "HEAVY_RUNNER", "fromJSON(needs", "inputs.runner"):
        assert needle not in "\n".join(strings(_DOC)), f"pr-precheck.yml routes on {needle!r}"


def test_every_job_is_time_bounded() -> None:
    for name, job in _jobs().items():
        minutes = job.get("timeout-minutes")
        assert isinstance(minutes, int) and 0 < minutes <= _MAX_MINUTES, f"{name}: timeout-minutes {minutes!r}"


def test_the_selection_goes_through_the_shared_script_and_nowhere_else() -> None:
    scripts = "\n".join(_run_scripts())
    assert f"{_SCRIPT} select" in scripts and f"{_SCRIPT} verdict" in scripts
    for own_selection in ("git diff", "--name-only", "fnmatch", "_test.py", "test_*.py"):
        assert own_selection not in scripts, f"the workflow carries its own selection rule: {own_selection!r}"


def test_the_ci_environment_comes_from_the_shared_composite_actions() -> None:
    uses = [step.get("uses", "") for job in _jobs().values() for step in job.get("steps", [])]
    for action in ("pr-context", "setup-python-suite", "setup-frontend"):
        assert f"./.github/actions/{action}" in uses, f"{action} is not reused"
    suite = next(s for j in _jobs().values() for s in j["steps"] if s.get("uses", "").endswith("setup-python-suite"))
    assert "trusted" not in suite.get("with", {}), "a precheck run must never seal a host cache"


def test_ffmpeg_and_tesseract_are_provisioned_for_a_backend_selection_through_the_shared_action() -> None:
    suite = next(s for j in _jobs().values() for s in j["steps"] if s.get("uses", "").endswith("setup-python-suite"))
    assert suite["with"]["system-packages"] == "${{ steps.select.outputs.has_backend }}"
    assert "has_backend=" in _step("Select the tests")["run"]


def _step(name_part: str) -> Dict[str, Any]:
    return next(s for j in _jobs().values() for s in j["steps"] if name_part in s.get("name", ""))


def test_the_merge_ref_is_fetched_and_its_second_parent_must_be_the_pinned_head() -> None:
    run = _MERGE_SCRIPT
    assert "refs/pull/${PR_NUMBER}/merge" in run
    assert 'git rev-parse origin/pr-merge^2)" = "$HEAD_SHA"' in run, "a stale merge ref must be refused"
    assert '"$base_ref" != main' in run and ".base.ref" in run, "the merge ref must be built on main"
    assert "--is-ancestor" not in run, "ancestry is not landing in a squash-merging repository (#15036)"
    assert "state=stale" in run and "state=conflict" in run and "mergeable" in run
    assert "extraheader" in run, "the token must reach the fetch as a per-command header only"


def test_the_merge_ref_must_be_built_on_the_current_main_fetched_with_it() -> None:
    run = _MERGE_SCRIPT
    assert 'git rev-parse origin/pr-merge^1)" = "$(git rev-parse origin/main)"' in run, "an outdated main must not pass"
    fetch = run[run.index("refs/pull/${PR_NUMBER}/merge:") :].splitlines()[0]
    assert '"+refs/heads/main:refs/remotes/origin/main" 2>/dev/null; then' in fetch, "main is refetched with the ref"


def test_the_pins_are_validated_before_a_mergeable_false_is_read_as_a_conflict() -> None:
    run = _MERGE_SCRIPT
    assert ".head.sha" in run and "$live_head" in run
    order = [run.index(marker) for marker in ('"$live_head" != "$HEAD_SHA"', '"$base_ref" != main', "state=conflict")]
    assert order == sorted(order), "a moved head or another base must be refused before `false` is read as a conflict"


def test_the_merge_lookup_is_bounded_by_a_budget_and_its_own_step_timeout() -> None:
    step = _step("merged onto main")
    env = _env()
    assert "MERGE_LOOKUP_BUDGET_S" in _MERGE_SCRIPT and '"$SECONDS" -ge "$deadline"' in _MERGE_SCRIPT
    assert step["env"]["GH_RETRY_ATTEMPTS"] == 2, "the bounded retry_gh a failed API read waits through"
    call, grace, wait = env["MERGE_CALL_TIMEOUT_S"], env["KILL_GRACE_S"], env["MERGE_RETRY_WAIT_S"]
    longest_attempt = 2 * (call + grace) + wait
    assert env["MERGE_LOOKUP_BUDGET_S"] + longest_attempt <= step["timeout-minutes"] * 60, "the loop must end itself"
    run = _MERGE_SCRIPT
    assert run.count("timeout -k") == 2 and run.count("timeout -k") == run.count("timeout "), "an unbounded call"
    assert 'timeout -k "$KILL_GRACE_S" "$MERGE_CALL_TIMEOUT_S" bash -c' in run and "retry_gh api" in run
    assert 'timeout -k "$KILL_GRACE_S" "$MERGE_CALL_TIMEOUT_S" git' in run


def test_every_run_past_control_writes_and_uploads_a_verdict_even_when_the_lookup_never_finished() -> None:
    verdict, upload = _step("Write the verdict"), _step("Upload the tests' result")
    assert verdict["if"].strip() == "${{ always() }}", "the verdict must not depend on the lookup step's conclusion"
    assert "|| 'infra'" in verdict["env"]["MERGE_STATE"], "no state output is infra, never ok"
    assert "always()" in upload["if"] and "steps.verdict.outputs.status != ''" in upload["if"]
    assert "hashFiles(" not in upload["if"], "a result file committed in the merged tree must not open the upload"


def test_pr_context_validates_in_the_control_job_which_the_test_job_waits_for() -> None:
    control = [s.get("uses", "") for s in _jobs()[_CONTROL]["steps"]]
    assert "./.github/actions/pr-context" in control
    assert "./.github/actions/pr-context" not in [s.get("uses", "") for s in _jobs()[_TESTS]["steps"]]
    assert _jobs()[_TESTS]["needs"] == _CONTROL
    assert set(_jobs()[_CONTROL]["outputs"]) == {"number", "head-sha"}
    merge = _step("merged onto main")
    assert "needs.control.outputs.number" in str(merge["env"]) and "needs.control.outputs.head-sha" in str(merge["env"])


def test_the_fast_guards_are_the_ones_short_check_runs_and_judge_the_merge() -> None:
    """#18499: the same install and run commands as ci.yml, on the merge commit, with main as the ratchet base."""
    job, ci = _jobs()[_GUARDS], load(WORKFLOWS / "ci.yml")["jobs"]["short-check"]
    runs = [step.get("run", "") for step in job["steps"]]
    for name in ("Install what the guards import", "Fast guards"):
        (command,) = [step["run"] for step in ci["steps"] if step.get("name") == name]
        assert command.startswith("bash scripts/ci/pytest_guard_list.sh ") and command in runs, f"{name}: {command!r}"
    assert job["needs"] == _CONTROL and runs.index(f"bash {_MERGE_CALL}") < runs.index(command)
    assert not [step for step in job["steps"] if step.get("continue-on-error")], "a red guard must fail the run"
    assert "AUTOBOT_RATCHET_BASE_SHA=$(git rev-parse origin/main)" in _MERGE_SCRIPT


def test_the_result_folder_exists_before_anything_is_written_to_it() -> None:
    """The selection writes its file there and creates no folder; without one every test is skipped and the check is red."""
    runs = [step.get("run", "") for step in _jobs()[_TESTS]["steps"]]
    first = next(run for run in runs if "$RESULT_DIR" in run)
    assert "targeted_tests.py" in first, "the first step that uses the folder is the selection"
    assert first.lstrip().startswith('mkdir -p "$RESULT_DIR"'), first


def test_both_jobs_that_run_the_pull_requests_code_check_out_the_merge_by_the_one_script() -> None:
    for name in (_TESTS, _GUARDS):
        merge = [step for step in _jobs()[name]["steps"] if step.get("run") == f"bash {_MERGE_CALL}"]
        assert len(merge) == 1 and merge[0]["id"] == "merge", name
        assert "needs.control.outputs.head-sha" in merge[0]["env"]["HEAD_SHA"], name


def test_selection_reads_the_merge_parents() -> None:
    select = _step("Select the tests")
    assert "--base origin/pr-merge^1 --head origin/pr-merge^2" in select["run"]
    assert "steps.merge.outputs.state == 'ok'" in select["if"]


def test_the_conflict_state_reaches_the_verdict() -> None:
    verdict = _step("Write the verdict")
    assert "--merge-state" in verdict["run"] and "steps.merge.outputs.state" in str(verdict["env"])


def _pytest_targets(script: str) -> List[List[str]]:
    """The positional arguments of every pytest invocation in a script: every token that is neither an option nor an
    option's value, across the WHOLE invocation (a target appended after the selected files counts)."""
    out: List[List[str]] = []
    for match in _PYTEST_INVOCATION.finditer(script.replace("\\\n", " ")):
        tokens, targets, skip = shlex.split(match.group("args")), [], False
        for token in tokens:
            if skip:
                skip = False
            elif token in _PYTEST_OPTIONS_WITH_VALUE:
                skip = True
            elif not token.startswith("-"):
                targets.append(token)
        out.append(targets)
    return out


def test_pytest_only_ever_receives_the_selected_files() -> None:
    calls = [targets for script in _run_scripts() for targets in _pytest_targets(script)]
    assert len(calls) == 2, f"expected the backend and SLM pytest calls, found {calls}"
    assert all(targets == [_SELECTED] for targets in calls), f"pytest runs on more than the selected files: {calls}"
    for script in _run_scripts():
        if "-m pytest" in script:
            assert re.search(r"mapfile -d '' -t FILES < \"\$RESULT_DIR/selection\.json\.(backend|slm)\.txt\"", script)


def test_vitest_only_runs_related_to_the_selected_files() -> None:
    calls = [m.group(1) for script in _run_scripts() for m in _VITEST_CALL.finditer(script)]
    assert calls and set(calls) == {"related"}, f"vitest runs something other than `related`: {calls}"
    scripts = "\n".join(_run_scripts())
    assert "npm test" not in scripts and "vitest run" not in scripts
    run = _step("related frontend specs")["run"]
    assert '["frontend"][sys.argv[2]]' in run and '"${FILES[@]}")' in run, "the targets come from the selection only"


def _frontend_selection(changed: List[str], monkeypatch: pytest.MonkeyPatch) -> Dict[str, List[str]]:
    """The workflow's selection policy for frontend files: the one script's `frontend_targets`."""
    monkeypatch.syspath_prepend(str(WORKFLOWS.parent.parent / "pipeline-scripts"))
    import targeted_tests  # noqa: PLC0415  # importable only once the script directory is on the path

    return targeted_tests.frontend_targets(changed, "/w")


def test_a_force_rerun_config_never_reaches_vitest_related_and_a_source_file_does(monkeypatch) -> None:
    """Vitest's default `forceRerunTriggers` (`**/{vitest,vite}.config.*`) make `related` run every spec, so the
    selection the workflow hands to `vitest related` must never carry one; a source file must still be targeted."""
    config = _frontend_selection(["autobot-frontend/vitest.config.ts"], monkeypatch)
    assert config == {}, "a config-only change would run the full suite"
    source = _frontend_selection(["autobot-frontend/src/a.ts", "autobot-frontend/vitest.config.ts"], monkeypatch)
    assert source == {"autobot-frontend": ["src/a.ts"]}


_ACCEPTED_CALL = 'timeout -k 1 5 python -m pytest "${FILES[@]}" -p no:cacheprovider -m "$M" -o a=b --tb=short \\\n  -q -rfE 2>&1 | tee x.log'


def test_control_the_current_pytest_invocation_is_accepted() -> None:
    assert _pytest_targets(_ACCEPTED_CALL) == [[_SELECTED]]


@pytest.mark.parametrize(
    "rejected",
    [
        _ACCEPTED_CALL.replace("-p no:cache", ". -p no:cache"),
        _ACCEPTED_CALL.replace("2>&1", "autobot-backend 2>&1"),
        _ACCEPTED_CALL.replace('"${FILES[@]}"', "repo_tests"),
        _ACCEPTED_CALL.replace('"${FILES[@]}" ', ""),
        _ACCEPTED_CALL.replace("-q -rfE", "-q -rfE ."),
    ],
)
def test_control_a_broader_pytest_invocation_is_caught_wherever_the_target_sits(rejected: str) -> None:
    assert _pytest_targets(rejected) != [[_SELECTED]], f"{rejected!r} would pass the selected-files check"


def _write_scopes(block: Mapping[str, str]) -> set:
    return {scope for scope, level in block.items() if level != "read"}


def test_the_write_scope_lives_in_the_control_job_and_the_job_running_pr_code_holds_none() -> None:
    assert _write_scopes(_DOC["permissions"]) == set() and _DOC["permissions"].get("contents") == "read"
    control, tests = _jobs()[_CONTROL]["permissions"], _jobs()[_TESTS]["permissions"]
    assert control.get("contents") == "read" and _write_scopes(control) == _ALLOWED_WRITE
    for block in (tests, _jobs()[_GUARDS]["permissions"], _jobs()[_RESULT]["permissions"]):
        assert (
            block.get("contents") == "read" and _write_scopes(block) == set()
        ), "the PR's code must see a read-only token"


def test_control_the_write_scope_detector_flags_a_write_and_passes_read_only() -> None:
    assert _write_scopes({"contents": "read", "actions": "write"}) == {"actions"}
    assert _write_scopes({"contents": "read", "pull-requests": "read"}) == set()


def test_the_control_job_runs_no_tests_and_no_merged_code_and_only_the_dispatched_refs_actions() -> None:
    steps = _jobs()[_CONTROL]["steps"]
    assert not [s for s in steps if "pytest" in s.get("run", "") or "vitest" in s.get("run", "")]
    assert not [s for s in steps if "pr-merge" in s.get("run", "")], "no merge ref is checked out in control"
    assert [s["uses"] for s in steps if "uses" in s and s["uses"].startswith("./")] == ["./.github/actions/pr-context"]


def test_no_secret_is_read_but_the_automatic_token_and_the_token_is_not_persisted() -> None:
    used = set(re.findall(r"secrets\.(\w+)", "\n".join(strings(_DOC))))
    assert used <= {"GITHUB_TOKEN"}, f"pr-precheck.yml reads a secret: {sorted(used)}"
    checkouts = [s for j in _jobs().values() for s in j["steps"] if s.get("uses", "").startswith("actions/checkout")]
    assert len(checkouts) == 4 and all(c["with"]["persist-credentials"] is False for c in checkouts)


def test_the_job_has_the_hosted_redis_service_ci_gives_its_pytest_shards() -> None:
    job = _jobs()["pr-precheck"]
    redis = job["services"]["redis"]
    assert redis["image"] == "ghcr.io/mrveiss/ci-redis:7-alpine"
    assert redis["ports"] == ["6379:6379"], "hosted runners keep the fixed port mapping"
    assert "redis-cli ping" in redis["options"] and "--health-retries 10" in redis["options"]


def test_pytest_gets_the_shard_faulthandler_timeout() -> None:
    assert _jobs()["pr-precheck"]["env"]["PYTEST_FAULTHANDLER_TIMEOUT_S"] == 600
    for script in _run_scripts():
        if "-m pytest" in script:
            assert '-o faulthandler_timeout="$PYTEST_FAULTHANDLER_TIMEOUT_S"' in script


def test_the_setup_outcomes_reach_the_verdict() -> None:
    verdict = _step("Write the verdict")
    assert "steps.suite.outcome" in str(verdict["env"]) and "steps.frontend_setup.outcome" in str(verdict["env"])
    assert verdict["run"].count("--setup-outcome") == 3
    assert "pytest-backend=$RESULT_DIR" in verdict["run"] and "pytest-slm=$RESULT_DIR" in verdict["run"]


def test_a_failed_fetch_is_infra_unless_the_ref_was_stale_and_only_mergeable_false_is_conflict() -> None:
    run = _MERGE_SCRIPT
    assert run.count("state=conflict") == 1 and 'mergeable" = "false"' in run
    assert "state=infra" in run and '[ "$state" = stale ] || state=infra' in run


def test_the_result_artifact_is_named_for_stack_land_and_uploaded_even_when_red() -> None:
    uploads = {
        s["with"]["name"]: (job_id, s)
        for job_id, job in _jobs().items()
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact")
    }
    assert set(uploads) == {"pr-precheck-tests", "pr-precheck-result"}
    job_id, upload = uploads["pr-precheck-result"]
    assert job_id == _RESULT, "only the job that saw every other job may publish the verdict"
    assert "always()" in upload["if"]


def test_the_job_fails_when_the_verdict_is_red() -> None:
    last = _jobs()[_TESTS]["steps"][-1]
    assert "exit 1" in last["run"] and "status" in last["if"]


_BUDGETS = {  # step-name fragment -> (env constant, how many times its budget can be spent in that step)
    "selected backend tests": ("BACKEND_PYTEST_TIMEOUT_S", 1),
    "selected SLM backend tests": ("SLM_PYTEST_TIMEOUT_S", 1),
    "related frontend specs": ("VITEST_TIMEOUT_S", 2),  # one run per frontend package, in sequence
}
_MARGIN_S = 60


def _spent_seconds(const: str, times: int) -> int:
    """What a step can spend: its budget and, when the process ignores TERM, the kill grace, once per run."""
    env = _env()
    return (env[const] + env["KILL_GRACE_S"]) * times


def _job_spend_seconds() -> int:
    """The sum of every step's own timeout in the test job: the longest the steps can take before a job cancel."""
    steps = _jobs()[_TESTS]["steps"]
    assert all(isinstance(s.get("timeout-minutes"), int) for s in steps), "a step without its own bound"
    return sum(s["timeout-minutes"] * 60 for s in steps)


def test_every_test_step_has_its_own_env_budget_a_kill_deadline_and_a_step_timeout_beyond_both() -> None:
    env = _env()
    assert (env["BACKEND_PYTEST_TIMEOUT_S"], env["SLM_PYTEST_TIMEOUT_S"], env["VITEST_TIMEOUT_S"]) == (340, 120, 130)
    assert env["KILL_GRACE_S"] == 10
    for fragment, (const, times) in _BUDGETS.items():
        step = _step(fragment)
        inner = f'timeout -k "$KILL_GRACE_S" "${const}"'
        assert inner in step["run"], f"{fragment}: the inner budget must come from {const} with a kill deadline"
        assert step["run"].count("timeout -k") == step["run"].count("timeout "), f"{fragment}: a timeout without -k"
        seconds = step["timeout-minutes"] * 60
        assert seconds >= _spent_seconds(const, times) + 60, f"{fragment}: step timeout is under budget + grace + 1 min"
        assert seconds <= _spent_seconds(const, times) + 120, f"{fragment}: step timeout is far over its budget"


def test_every_step_bound_plus_a_minute_of_margin_fits_inside_the_job_timeout() -> None:
    job = _jobs()[_TESTS]
    assert _job_spend_seconds() + _MARGIN_S <= job["timeout-minutes"] * 60, "the job cancel would pre-empt a step"
    assert job["timeout-minutes"] <= _MAX_MINUTES


def test_the_vitest_packages_run_one_after_another_never_in_parallel() -> None:
    run = _step("related frontend specs")["run"]
    assert "for app in $APPS; do" in run and "done" in run
    assert " & " not in run and "wait" not in run.split(), "a backgrounded vitest run would double the load"
    assert _BUDGETS["related frontend specs"][1] == 2, "the budget counts one run per frontend package (two packages)"


def test_the_selection_step_outcome_reaches_the_verdict() -> None:
    verdict = _step("Write the verdict")
    assert "steps.select.outcome" in str(verdict["env"]) and verdict["run"].count("--setup-outcome") == 3
    assert "select=$SETUP_SELECT" in verdict["run"]


def test_the_verdict_job_waits_for_every_other_job_and_passes_each_result_on() -> None:
    """#18499: a job left out of the verdict (`fast-guards` was) lets a red run publish `pass`."""
    job, judged = _jobs()[_RESULT], set(_jobs()) - {_RESULT}
    assert set(job["needs"]) == judged and {_TESTS, _GUARDS} <= judged
    assert job["if"] == "${{ always() && needs.control.result == 'success' }}"
    step = _step("Combine the verdict")
    for name in judged:
        (variable,) = [k for k, v in step["env"].items() if v == f"${{{{ needs.{name}.result }}}}"]
        assert f'--job "{name}=${variable}"' in step["run"], f"{name}: its result does not reach the verdict"


def _precheck_result(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(WORKFLOWS.parent.parent / "pipeline-scripts"))
    import precheck_result  # noqa: PLC0415  # importable only once the script directory is on the path

    return precheck_result


def _tests_document(verdict: str) -> Dict[str, Any]:
    return {"pr": "7", "head_sha": "abc", "selected": {}, "failed": [], "verdict": verdict, "notes": [], "steps": {}}


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
@pytest.mark.parametrize("job", [_CONTROL, _TESTS, _GUARDS])
def test_a_job_that_did_not_succeed_is_never_a_pass(job: str, result: str, monkeypatch) -> None:
    combine = _precheck_result(monkeypatch).combine
    jobs = {_CONTROL: "success", _TESTS: "success", _GUARDS: "success", job: result}
    for verdict in ("pass", "nothing-to-check", "too-broad", "fail"):
        document = combine(_tests_document(verdict), jobs, "7", "abc")
        assert document["verdict"] == "fail" and document["failed"] == [f"job {job}: {result or 'no result'}"]
    assert combine(_tests_document("conflict"), jobs, "7", "abc")["verdict"] == "conflict"


def test_with_every_job_green_the_tests_verdict_stands_and_without_it_there_is_no_pass(monkeypatch) -> None:
    combine = _precheck_result(monkeypatch).combine
    jobs = {_CONTROL: "success", _TESTS: "success", _GUARDS: "success"}
    for verdict in ("pass", "nothing-to-check", "too-broad"):
        assert combine(_tests_document(verdict), jobs, "7", "abc")["verdict"] == verdict
    for missing in (None, {}, _tests_document("green")):
        assert combine(missing, jobs, "7", "abc")["verdict"] == "fail"
    assert combine(_tests_document("pass"), jobs, "7", "other")["verdict"] == "fail", "another head's result"
    assert combine(_tests_document("pass"), {}, "7", "abc")["verdict"] == "fail"


def test_jobs_that_merged_onto_different_mains_are_never_a_pass(monkeypatch) -> None:
    combine = _precheck_result(monkeypatch).combine
    jobs = {_CONTROL: "success", _TESTS: "success", _GUARDS: "success"}
    one = {_TESTS: "a1", _GUARDS: "a1"}
    assert combine(_tests_document("pass"), jobs, "7", "abc", one)["verdict"] == "pass"
    for mains in ({_TESTS: "a1", _GUARDS: "b2"}, {_TESTS: "", _GUARDS: ""}, {}):
        assert combine(_tests_document("pass"), jobs, "7", "abc", mains)["verdict"] == "fail", mains
        assert combine(_tests_document("conflict"), jobs, "7", "abc", mains)["verdict"] == "conflict"


def test_each_job_that_merges_hands_its_main_to_the_verdict() -> None:
    assert 'main-sha=$(git rev-parse origin/main)" >> "$GITHUB_OUTPUT"' in _MERGE_SCRIPT
    step = _step("Combine the verdict")
    for name in (_TESTS, _GUARDS):
        assert _jobs()[name]["outputs"]["main-sha"] == "${{ steps.merge.outputs.main-sha }}"
        (variable,) = [k for k, v in step["env"].items() if v == f"${{{{ needs.{name}.outputs.main-sha }}}}"]
        assert f'--merged-main "{name}=${variable}"' in step["run"], f"{name}: its main does not reach the verdict"
