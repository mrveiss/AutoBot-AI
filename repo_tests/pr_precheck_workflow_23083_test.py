# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""pr-precheck.yml stays hosted, bounded, targeted-only and routed through the one selection script (#23083).

The pre-stack check exists so one pull request's own defect surfaces in minutes without queueing behind (or
competing with) a landing stack. Each of these properties is what makes that true, so each is pinned:

* every job runs on a literal GitHub-hosted runner, never the self-hosted pool;
* the run is bounded (20 minutes at most) and its step budgets sum to less than that;
* the tests are selected by ``pipeline-scripts/targeted_tests.py`` and by nothing else in the workflow;
* pytest and vitest only ever receive the selected files, never a directory, a root or the suite;
* the token carries no write scope beyond the one ``pr-context`` needs to cancel a stale dispatch; no secret is read.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

import pytest
from repo_tests._pr_dispatch import WORKFLOWS, dispatch_inputs, load, strings, triggers

_PATH = WORKFLOWS / "pr-precheck.yml"
_DOC = load(_PATH)
_TEXT = _PATH.read_text(encoding="utf-8")
_MAX_MINUTES = 20
_HOSTED = {"ubuntu-latest", "ubuntu-24.04"}
#: Scopes allowed to be anything but `read`: `pr-context` cancels a stale dispatch through the Actions API.
_ALLOWED_WRITE = {"actions"}
_SCRIPT = "pipeline-scripts/targeted_tests.py"
_PYTEST_CALL = re.compile(r"-m pytest\s+(\S+)")
_VITEST_CALL = re.compile(r"vitest\s+(\S+)")


def _jobs() -> Dict[str, Dict[str, Any]]:
    return _DOC["jobs"]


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


def test_there_is_at_least_one_job_and_every_job_is_hosted() -> None:
    assert _jobs(), "no jobs parsed: the guard would pass vacuously"
    for name, job in _jobs().items():
        assert "uses" not in job, f"{name}: a reusable workflow would route its own runner"
        assert job["runs-on"] in _HOSTED, f"{name}: runs-on {job['runs-on']!r} is not a literal hosted runner"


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


def _step(name_part: str) -> Dict[str, Any]:
    return next(s for j in _jobs().values() for s in j["steps"] if name_part in s.get("name", ""))


def test_the_merge_ref_is_fetched_and_its_second_parent_must_be_the_pinned_head() -> None:
    run = _step("merged onto main")["run"]
    assert "refs/pull/${PR_NUMBER}/merge" in run
    assert 'git rev-parse origin/pr-merge^2)" = "$HEAD_SHA"' in run, "a stale merge ref must be refused"
    assert '"$base_ref" = main' in run and ".base.ref" in run, "the merge ref must be built on main"
    assert "--is-ancestor" not in run, "ancestry is not landing in a squash-merging repository (#15036)"
    assert "state=stale" in run and "state=conflict" in run and "mergeable" in run
    assert "extraheader" in run, "the token must reach the fetch as a per-command header only"


def test_pr_context_runs_before_the_merge_ref_is_fetched_and_selection_reads_the_merge_parents() -> None:
    names = [s.get("name", s.get("uses", "")) for s in list(_jobs().values())[0]["steps"]]
    assert names.index("./.github/actions/pr-context") < names.index(_step("merged onto main")["name"])
    select = _step("Select the tests")
    assert "--base origin/pr-merge^1 --head origin/pr-merge^2" in select["run"]
    assert "steps.merge.outputs.state == 'ok'" in select["if"]


def test_the_conflict_state_reaches_the_verdict() -> None:
    verdict = _step("Write the verdict")
    assert "--merge-state" in verdict["run"] and "steps.merge.outputs.state" in str(verdict["env"])


def test_pytest_only_ever_receives_the_selected_files() -> None:
    calls = [m.group(1) for script in _run_scripts() for m in _PYTEST_CALL.finditer(script)]
    assert len(calls) == 2, f"expected the backend and SLM pytest calls, found {calls}"
    assert set(calls) == {'"${FILES[@]}"'}, f"pytest runs on something other than the selected files: {calls}"


def test_vitest_only_runs_related_to_the_selected_files() -> None:
    calls = [m.group(1) for script in _run_scripts() for m in _VITEST_CALL.finditer(script)]
    assert calls and set(calls) == {"related"}, f"vitest runs something other than `related`: {calls}"
    scripts = "\n".join(_run_scripts())
    assert "npm test" not in scripts and "vitest run" not in scripts


@pytest.mark.parametrize("bad", ["pytest autobot-backend", "pytest repo_tests", "pytest .", "pytest\n", "-m pytest -q"])
def test_control_a_full_suite_call_would_be_caught(bad: str) -> None:
    found = [m.group(1) for m in _PYTEST_CALL.finditer(f"python {bad.replace('pytest', '-m pytest', 1)}")] or ["<none>"]
    assert found != ['"${FILES[@]}"'], f"{bad!r} would pass the selected-files check"


def test_permissions_hold_no_write_scope_beyond_the_stale_dispatch_cancel() -> None:
    blocks = [_DOC["permissions"]] + [job["permissions"] for job in _jobs().values() if "permissions" in job]
    for block in blocks:
        assert block.get("contents") == "read"
        writes = {scope for scope, level in block.items() if level != "read"}
        assert writes <= _ALLOWED_WRITE, f"unexpected write scope(s): {sorted(writes - _ALLOWED_WRITE)}"


def test_no_secret_is_read_but_the_automatic_token_and_the_token_is_not_persisted() -> None:
    used = set(re.findall(r"secrets\.(\w+)", "\n".join(strings(_DOC))))
    assert used <= {"GITHUB_TOKEN"}, f"pr-precheck.yml reads a secret: {sorted(used)}"
    checkout = next(s for j in _jobs().values() for s in j["steps"] if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"]["persist-credentials"] is False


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
    run = _step("merged onto main")["run"]
    assert run.count("state=conflict") == 1 and 'mergeable" = "false"' in run
    assert "state=infra" in run and '[ "$state" = stale ] || state=infra' in run


def test_the_result_artifact_is_named_for_stack_land_and_uploaded_even_when_red() -> None:
    steps = [s for j in _jobs().values() for s in j["steps"]]
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact"))
    assert upload["with"]["name"] == "pr-precheck-result"
    assert "always()" in upload["if"]


def test_the_job_fails_when_the_verdict_is_red() -> None:
    last = list(_jobs().values())[0]["steps"][-1]
    assert "exit 1" in last["run"] and "status" in last["if"]


_BUDGETS = {  # step-name fragment -> (env constant, how many times its budget can be spent in that step)
    "selected backend tests": ("BACKEND_PYTEST_TIMEOUT_S", 1),
    "selected SLM backend tests": ("SLM_PYTEST_TIMEOUT_S", 1),
    "related frontend specs": ("VITEST_TIMEOUT_S", 2),  # one run per frontend package, in sequence
}
_MARGIN_S = 120


def _test_budget_seconds() -> int:
    env = _jobs()["pr-precheck"]["env"]
    return sum(env[const] * times for const, times in _BUDGETS.values())


def test_every_test_step_has_its_own_env_budget_and_a_step_timeout_of_that_plus_a_minute() -> None:
    env = _jobs()["pr-precheck"]["env"]
    assert (env["BACKEND_PYTEST_TIMEOUT_S"], env["SLM_PYTEST_TIMEOUT_S"], env["VITEST_TIMEOUT_S"]) == (420, 150, 180)
    for fragment, (const, times) in _BUDGETS.items():
        step = _step(fragment)
        assert f'timeout "${const}"' in step["run"], f"{fragment}: the inner budget must come from {const}"
        minutes = step["timeout-minutes"]
        assert (
            minutes * 60 >= env[const] * times + 60
        ), f"{fragment}: step timeout {minutes} min is under budget + 1 min"
        assert (
            minutes * 60 <= env[const] * times + 120
        ), f"{fragment}: step timeout {minutes} min is far over its budget"


def test_the_step_budgets_plus_two_minutes_of_margin_fit_inside_the_job_timeout() -> None:
    job = _jobs()["pr-precheck"]
    assert _test_budget_seconds() + _MARGIN_S <= job["timeout-minutes"] * 60, "the job cancel would pre-empt a step"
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
