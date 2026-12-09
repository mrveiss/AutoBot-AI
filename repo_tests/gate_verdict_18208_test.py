# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The verdict script behind every required-context gate in ci.yml (#18208).

`.github/actions/gate-verdict/verdict.sh` is the one place the order of the checks is
decided. Its contract, in order: failed detection fails; a draft pull request fails
("draft: mark ready for review", D4); a gate that does not apply passes "not affected";
verified work passes; anything else fails. These tests drive the real script over every
branch, so a reorder that lets a draft pass, or lets a skipped suite read as verified
(#18106), reddens by name.
"""

import re

import pytest
import yaml
from ci_run_supersession import WORKFLOW_SUFFIXES
from repo_tests._gate_verdict_driver import BASE, SCRIPT
from repo_tests._gate_verdict_driver import run_verdict as _run
from repo_tests._gate_verdict_driver import run_verdict_env
from repo_tests._paths import repo_root
from repo_tests.ci_python_shard_heavy_runner_test import evaluate


def test_the_script_exists_and_is_executable_shaped():
    assert SCRIPT.is_file()
    assert SCRIPT.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash")


def test_verified_work_passes():
    rc, out = _run()
    assert rc == 0 and "verified" in out


def test_a_gate_that_does_not_apply_passes_and_says_so():
    rc, out = _run(GATE_APPLIES="false", GATE_WORK_OK="false", GATE_WORK_DETAIL="run-x=skipped")
    assert rc == 0 and "not affected" in out


def test_an_empty_detection_result_is_an_error_not_a_pass():
    """`needs.changes.result` is never empty in a real run; if it ever were, the gate must not pass."""
    rc, _ = _run(GATE_CHANGES_RESULT="", GATE_APPLIES="false")
    assert rc != 0


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_failed_detection_fails_closed_even_when_nothing_applies(result):
    rc, out = _run(GATE_CHANGES_RESULT=result, GATE_APPLIES="false")
    assert rc == 1 and "path detection" in out


def test_a_draft_pull_request_fails_with_the_reason_never_skips():
    rc, out = _run(GATE_DRAFT="true", GATE_APPLIES="true", GATE_WORK_OK="false", GATE_WORK_DETAIL="run-x=skipped")
    assert rc == 1 and "draft: mark ready for review" in out


def test_a_draft_fails_even_when_the_gate_would_not_apply():
    """D4: the draft check comes BEFORE 'not affected', so a docs-only draft is red, not green."""
    rc, out = _run(GATE_DRAFT="true", GATE_APPLIES="false")
    assert rc == 1 and "draft: mark ready for review" in out


def test_a_pull_request_without_land_next_fails_closed_before_anything_else():
    """#20825: only the land-next pull requests run; the gate fails first, even when detection and work are fine."""
    rc, out = _run(GATE_ADMITTED="false")
    assert rc == 1 and "not admitted to a CI slot" in out
    rc, out = _run(GATE_ADMITTED="false", GATE_CHANGES_RESULT="skipped", GATE_APPLIES="false")
    assert rc == 1 and "not admitted to a CI slot" in out
    assert _run(GATE_ADMITTED="false", GATE_EVENT="push")[0] == 0, "a push has no label"


def test_an_unadmitted_pull_request_fails_whatever_the_other_inputs_say():
    """No input combination passes an un-admitted pull_request (#20825): an unrelated label never reaches here."""
    import itertools

    for changes, applies, work_ok, draft, held in itertools.product(
        ("success", "skipped", "failure", "cancelled"),
        ("true", "false"),
        ("true", "false"),
        ("true", "false"),
        ("true", "false"),
    ):
        rc, out = _run(
            GATE_ADMITTED="false",
            GATE_CHANGES_RESULT=changes,
            GATE_APPLIES=applies,
            GATE_WORK_OK=work_ok,
            GATE_DRAFT=draft,
            GATE_HELD=held,
            GATE_DRAFT_GATED="false",
        )
        assert rc == 1 and "not admitted to a CI slot" in out, (changes, applies, work_ok, draft, held, out)


def test_preflight_fails_closed_when_the_gate_applies():
    """#22910: unrun work is neither passed nor skipped (mirrors held, #21490), even with work_ok claimed true."""
    for work_ok in ("true", "false"):
        rc, out = _run(GATE_PREFLIGHT="true", GATE_WORK_OK=work_ok)
        assert rc == 1 and "preflight: not verified, not mergeable" in out, out


def test_preflight_still_passes_a_gate_that_does_not_apply():
    rc, out = _run(GATE_PREFLIGHT="true", GATE_APPLIES="false", GATE_WORK_OK="false")
    assert rc == 0 and "not affected" in out


def test_draft_held_and_unadmitted_win_over_preflight():
    rc, out = _run(GATE_PREFLIGHT="true", GATE_ADMITTED="false")
    assert rc == 1 and "not admitted to a CI slot" in out
    rc, out = _run(GATE_PREFLIGHT="true", GATE_DRAFT="true")
    assert rc == 1 and "draft: mark ready for review" in out
    rc, out = _run(GATE_PREFLIGHT="true", GATE_HELD="true")
    assert rc == 1 and "held:" in out
    rc, out = _run(GATE_PREFLIGHT="true", GATE_CHANGES_RESULT="failure")
    assert rc == 1 and "path detection" in out


@pytest.mark.parametrize("value", [None, "false", ""])
def test_unset_or_false_preflight_has_no_effect(value):
    override = {} if value is None else {"GATE_PREFLIGHT": value}
    rc, out = _run(**override)
    assert rc == 0 and "verified" in out
    rc, out = _run(GATE_WORK_OK="false", **override)
    assert rc == 1 and "preflight" not in out


_VERDICT_GATES = {
    "code-quality",
    "python-suite",
    "startup-import-smoke",
    "unit-tests",
    "smoke-test",
    "api-wiring",
    "migration-matrix",
    "verify-generated-types",
    "verify-precommit-config",
}
_HEAVY_RUN_JOBS = [
    "provision-packages",
    "python-shard",
    "run-python-frontend-guards",
    "frontend-related-specs",
    "frontend-tests",
    "run-startup-import-smoke",
    "run-frontend-test",
    "run-docker-smoke",
    "run-api-wiring",
    "run-migration-gate",
    "run-codeql",
    "run-ai-security-review",
    "run-npm-package-tests",
    "run-slm-frontend",
]


_RUNS_ON_PREFLIGHT = {"code-quality", "verify-generated-types", "verify-precommit-config"}


def test_every_required_gate_but_the_preflight_ones_passes_preflight_to_the_verdict():
    """#22910: a gate that forgets `preflight` reads skipped heavy work as `skipped`.

    The gates whose work runs on pre-flight must not pass it.
    """
    jobs = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    seen = set()
    for name, job in jobs.items():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).endswith("actions/gate-verdict"):
                passes = "preflight" in step["with"]
                assert passes == (name not in _RUNS_ON_PREFLIGHT), name
                seen.add(name)
    assert seen == _VERDICT_GATES


def test_generated_types_runs_on_preflight_and_its_auto_fix_never_does():
    assert "preflight" not in str(_ci_job("run-generated-types")["if"])
    assert "outputs.preflight != 'true'" in " ".join(str(_ci_job("run-auto-fix-types")["if"]).split())


def _holds(job: dict, **outputs: str) -> bool:
    """The job's `if`, evaluated: every `needs.changes.outputs.<k>` is 'true' (the exclusions `frontend_only` and `held` 'false') unless `outputs` overrides it, and the
    always-true status functions are dropped. Behaviour, not text: `||` for `&&` or an extra `|| true` changes it."""
    expr = " ".join(str(job["if"]).split()).replace("!cancelled() &&", "").replace("always() &&", "")
    ctx = {ref: "true" for ref in re.findall(r"needs\.changes\.outputs\.\w+", expr)}
    ctx.update({f"needs.changes.outputs.{k}": "false" for k in ("frontend_only", "held")})  # `!= 'true'` exclusions
    ctx.update({f"needs.changes.outputs.{k}": v for k, v in outputs.items()})
    return bool(evaluate(expr, ctx))


def test_precommit_and_the_secret_scan_run_on_preflight_without_the_heavy_scans():
    """#22910: the pre-commit sweep and the whole-tree secret scan are cheap and secret-free; deps and SAST stay off."""
    assert "preflight" not in str(_ci_job("run-precommit")["if"])
    sec = _ci_job("run-security")
    # The scan runs when ready and EITHER the diff asks for it OR the run is a pre-flight; never when not ready.
    assert _holds(sec, preflight="true", run_security="false")
    assert _holds(sec, preflight="false", run_security="true")
    assert not _holds(sec, preflight="false", run_security="false")
    assert not _holds(sec, ready="false", preflight="true", run_security="true")
    with_ = _ci_job("run-security")["with"]
    for key, flag in (("deps", "run_deps_scan"), ("static_analysis", "run_static_analysis")):
        assert with_[key] == "${{ needs.changes.outputs.preflight != 'true' && needs.changes.outputs." + flag + " }}"


@pytest.mark.parametrize("name", ["preflight-reach-guards", "preflight-api-contract"])
def test_the_preflight_only_guard_jobs_run_on_preflight_and_nowhere_else(name):
    job = _ci_job(name)
    assert _holds(job, preflight="true"), name
    assert not _holds(job, preflight="false"), name
    assert "short-check" in job["needs"], name


@pytest.mark.parametrize("name", _HEAVY_RUN_JOBS)
def test_every_heavy_job_carries_the_preflight_clause(name):
    job = _ci_job(name)
    assert not _holds(job, preflight="true"), name  # a pre-flight never runs the full tier
    assert _holds(job, preflight="false"), name  # and the clause is the only thing that stops it


def test_changes_refuses_preflight_on_a_ref_that_is_not_a_pull_request_head():
    steps = _ci_job("changes")["steps"]
    refuse = next(s for s in steps if "Refuse a preflight run" in s.get("name", ""))
    cond = refuse["if"]
    assert "inputs.tier == 'preflight'" in cond and "steps.pr.outputs.is-pr != 'true'" in cond
    for ref in ("refs/heads/main", "refs/heads/release", "refs/heads/stack/", "refs/tags/"):
        assert ref in cond, ref
    assert "exit 1" in refuse["run"]
    assert steps.index(refuse) > next(i for i, s in enumerate(steps) if s.get("id") == "pr")


def test_a_preflight_dispatch_has_its_own_concurrency_group():
    group = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["concurrency"]["group"]
    assert "inputs.tier == 'preflight'" in group and "-preflight" in group


def test_the_verdict_has_no_no_op_success_path():
    """The old `noop` input made an un-admitted PR green on its first routine label.

    It also masked a red on an admitted one.
    """
    assert "NOOP" not in SCRIPT.read_text(encoding="utf-8").upper().replace("NO-OP SUCCESS", "")
    rc, out = _run(GATE_NOOP="true", GATE_ADMITTED="false", GATE_WORK_OK="false")
    assert rc == 1 and "no-op" not in out, "a stale GATE_NOOP must not pass anything"


def test_a_draft_does_not_fail_the_one_context_that_runs_on_drafts():
    """verify-precommit-config carries SPDX and symlink checks that cover every PR (#17957)."""
    rc, out = _run(GATE_CONTEXT="verify-precommit-config", GATE_DRAFT="true", GATE_DRAFT_GATED="false")
    assert rc == 0, out


def test_draft_only_matters_on_pull_request():
    """A push or merge_group has no draft; a stale `true` must not fail it."""
    for event in ("push", "merge_group"):
        rc, out = _run(GATE_EVENT=event, GATE_DRAFT="true")
        assert rc == 0, (event, out)


@pytest.mark.parametrize("detail", ["run-x=skipped", "run-x=failure", "run-x=cancelled", ""])
def test_a_skipped_or_failed_suite_that_applies_is_not_evidence(detail):
    """#18106: a draft-era replay once left python-suite `skipped` with zero shards run."""
    rc, out = _run(GATE_WORK_OK="false", GATE_WORK_DETAIL=detail)
    assert rc == 1 and "did not pass" in out


def test_an_unset_admitted_is_not_admitted():
    """Fail closed (#20825): a caller that never passes `admitted` must not read as admitted."""
    env = {k: v for k, v in BASE.items() if k != "GATE_ADMITTED"}
    result = run_verdict_env(env)
    assert result.returncode == 1 and "not admitted to a CI slot" in result.stdout + result.stderr


@pytest.mark.parametrize(
    "missing", ["GATE_CONTEXT", "GATE_CHANGES_RESULT", "GATE_APPLIES", "GATE_WORK_OK", "GATE_EVENT"]
)
def test_a_missing_input_is_an_error_not_a_pass(missing):
    env = {k: v for k, v in BASE.items() if k != missing}
    assert run_verdict_env(env).returncode != 0


# --- ci.yml wiring of the gates (review of #19621) ---------------------------------------------
_WORKFLOWS = repo_root() / ".github" / "workflows"


def _ci_job(name):
    jobs = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    return jobs[name]


def _step_with(job, action):
    return next(s for s in job["steps"] if str(s.get("uses", "")).endswith(action))["with"]


def test_python_suite_gate_sees_a_cancelled_provision():
    """If only provision-packages is cancelled the shards read skipped: the gate must end cancelled, not red."""
    job = _ci_job("python-suite")
    assert "provision-packages" in job["needs"]
    results = _step_with(job, "cancel-run-on-cancelled-upstream")["results"]
    assert "needs.provision-packages.result" in results
    # control: the shard result is still there, so the assertion above is not satisfied by a rewrite
    assert "needs.python-shard.result" in results


def test_types_gate_applies_and_fails_on_either_types_job():
    """The SLM freshness job is a real part of the verdict: it applies it, and its failure fails the gate."""
    verdict = _step_with(_ci_job("verify-generated-types"), "gate-verdict")
    assert "run_types" in verdict["applies"] and "run_slm_types" in verdict["applies"]
    assert "outputs.ok" in verdict["work-ok"] and "outputs.slm_ok" in verdict["work-ok"]
    body = yaml.safe_load((_WORKFLOWS / "_gate-generated-types.yml").read_text(encoding="utf-8"))
    assert "slm_ok" in body[True]["workflow_call"]["outputs"]
    slm = body["jobs"]["verify-generated-types-slm"]
    assert slm["outputs"]["ok"] == "${{ steps.done.outputs.ok }}"
    assert slm["steps"][-1]["id"] == "done"  # last step, so it is reached only when every step passed


def _workflow_files(directory):
    return [p for p in sorted(directory.iterdir()) if p.suffix in WORKFLOW_SUFFIXES]


def _inherits(text):
    return [m.start() for m in re.finditer(r"""^\s*secrets:\s*(?:inherit|"inherit"|'inherit')(?![\w-])""", text, re.M)]


def test_no_workflow_passes_every_secret_with_inherit():
    """Each reusable body names the secrets it reads; the caller passes those names and nothing else."""
    workflows = _workflow_files(_WORKFLOWS)
    # A listing that found nothing would report the same clean result as a compliant tree.
    assert len(workflows) >= 40, f"only {len(workflows)} workflows listed: the sweep did not look"
    offenders = [p.name for p in workflows if _inherits(p.read_text(encoding="utf-8"))]
    assert not offenders, f"`secrets: inherit` in {offenders}: pass the named secrets instead"


def test_the_inherit_detector_catches_a_planted_one():
    assert _inherits("jobs:\n  x:\n    uses: ./a.yml\n    secrets: inherit  # note\n")
    assert not _inherits("jobs:\n  x:\n    secrets:\n      A: ${{ secrets.A }}\n")


@pytest.mark.parametrize("value", ['"inherit"', "'inherit'", "inherit"])
def test_the_inherit_detector_catches_each_quoted_form(value):
    assert _inherits(f"jobs:\n  x:\n    secrets: {value}\n")


def test_the_sweep_reads_both_yaml_suffixes(tmp_path):
    for name in ("a.yml", "b.yaml", "c.txt"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert [p.name for p in _workflow_files(tmp_path)] == ["a.yml", "b.yaml"]


@pytest.mark.parametrize(
    ("body", "secret"),
    [("_gate-code-quality.yml", "CONVENTIONS_DENYLIST"), ("_gate-ai-security-review.yml", "CLAUDE_CODE_OAUTH_TOKEN")],
)
def test_a_reusable_body_declares_exactly_the_secrets_it_reads(body, secret):
    text = (_WORKFLOWS / body).read_text(encoding="utf-8")
    declared = set(yaml.safe_load(text)[True]["workflow_call"].get("secrets", {}))
    read = set(re.findall(r"secrets\.([A-Z0-9_]+)", text)) - {"GITHUB_TOKEN"}
    assert declared == read == {secret}
    caller = {
        j: v
        for j, v in yaml.safe_load((_WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"].items()
        if v.get("uses", "").endswith(body)
    }
    assert [set(v["secrets"]) for v in caller.values()] == [{secret}]
