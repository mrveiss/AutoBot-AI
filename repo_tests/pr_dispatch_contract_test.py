# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The dispatch contract between the PR coordinator and the workflows (#20825).

The coordinator (dev-skills ``scripts/pr-coordinator``, ``dispatch_workflow``) dispatches six workflows with
three inputs; ``ci.yml``'s ``fan-out`` dispatches every path-filtered advisory workflow ("satellite") with the
same three. A rename on either side makes every dispatch answer HTTP 422, so the names are pinned here:

* the six coordinator-dispatched files declare ``pr_number``, ``head_sha``, ``base_sha`` as REQUIRED strings,
  except ``ci.yml``'s ``pr_number``: optional, because a ``stack/*`` tip is dispatched without one (#22843);
* every satellite declares them (optional: ten of them keep a manual ``workflow_dispatch`` of their own);
* the keys of ``.github/filters/satellite-paths*.yml`` are exactly the satellite workflow files;
* a dispatched run validates its pins (``pr-context``) before any step reads a fact it looked up, and keys its
  concurrency group on the pull request number, cancelling superseded runs in PR mode only (no `push` trigger exists on a
  check, owner rule 2026-12-09).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set

import pytest
import yaml
from repo_tests._pr_dispatch import (
    ACTIONS,
    COORDINATOR_DISPATCHED,
    FILTERS,
    PINS,
    REPO_ROOT,
    WORKFLOWS,
    dispatch_inputs,
    filter_files,
    load,
    satellite_keys,
    triggers,
)
from scheduled_failure_report import workflow_files

#: Pins a coordinator-dispatched workflow keeps optional on purpose (#22843: ci.yml runs on a stack tip, no pull request).
STACK_OPTIONAL = {"ci.yml": {"pr_number"}}

#: Dispatched workflows whose concurrency group is deliberately NOT per pull request, with the reason.
GLOBAL_GROUP = {
    "marker-tests.yml": "one global queue (a GitHub-hosted, scheduled long suite): runs wait their turn and are never cancelled"
}

FANOUT_BASE_LISTS = re.compile(r'(main_only|main_or_release|release_only)="([^"]*)"')


def _declaring_pins() -> Set[str]:
    return {p.name for p in workflow_files(WORKFLOWS) if set(PINS) <= set(dispatch_inputs(load(p)))}


def pin_problems(doc: Dict[Any, Any], *, required: bool, optional: Set[str] = frozenset()) -> List[str]:
    inputs = dispatch_inputs(doc)
    found = [f"missing input `{pin}`" for pin in PINS if pin not in inputs]
    for pin in PINS:
        spec = inputs.get(pin) or {}
        if pin in inputs and spec.get("type") != "string":
            found.append(f"`{pin}` is not a string input")
        if pin in inputs and bool(spec.get("required")) != (required and pin not in optional):
            found.append(f"`{pin}` must be {'required' if required and pin not in optional else 'optional'}")
    return found


def unvalidated_reads(job: Dict[str, Any]) -> List[str]:
    """Steps reading ``steps.pr.outputs`` before the ``pr-context`` step that defines ``pr`` ran."""
    steps = job.get("steps") or []
    defined = next((i for i, s in enumerate(steps) if s.get("id") == "pr" and "pr-context" in str(s.get("uses"))), None)
    reads = [i for i, s in enumerate(steps) if "steps.pr." in yaml.safe_dump(s) and s.get("id") != "pr"]
    return [str(i) for i in reads if defined is None or i < defined]


def test_the_coordinator_dispatches_six_workflows_with_required_pins() -> None:
    assert len(COORDINATOR_DISPATCHED) == 6
    # #22843: ci.yml's `pr_number` is optional (a stack run has none); head_sha and base_sha stay required.
    problems = {
        n: pin_problems(load(WORKFLOWS / n), required=True, optional=STACK_OPTIONAL.get(n, set()))
        for n in COORDINATOR_DISPATCHED
    }
    assert {n: p for n, p in problems.items() if p} == {}


def test_every_satellite_declares_the_pins_and_the_filter_keys_are_the_satellite_files() -> None:
    keys = satellite_keys()
    assert len(keys) >= 25, f"the filter files hold {len(keys)} keys; the parse found almost nothing"
    files = {p.stem: p for p in workflow_files(WORKFLOWS)}
    assert not (keys - set(files)), f"filter keys with no workflow file: {sorted(keys - set(files))}"
    assert {
        n: pin_problems(load(files[k]), required=False)
        for k in keys
        for n in [files[k].name]
        if pin_problems(load(files[k]), required=False)
    } == {}
    declaring = {n.removesuffix(".yml") for n in _declaring_pins()} - {
        c.removesuffix(".yml") for c in COORDINATOR_DISPATCHED
    }
    assert (
        declaring == keys
    ), f"declares the pins without a filter key: {sorted(declaring - keys)}; key without pins: {sorted(keys - declaring)}"


def test_every_filter_key_is_unique_across_the_filter_directory() -> None:
    seen: Dict[str, str] = {}
    for path in filter_files():
        for key in load(path):
            assert key not in seen, f"{key} is in both {seen[key]} and {path.name}"
            seen[key] = path.name


def test_the_hardened_smoke_runs_for_its_own_surface_and_not_for_every_change() -> None:
    """#15361: the plain smoke test covers every image source; this one adds the overlay, so `**` would run both."""
    paths = load(FILTERS / "satellite-paths.yml")["hardened-smoke-test"]
    assert not {"**", "**/*"} & set(paths) and {"docker-compose*.yml", ".github/smoke/**"} <= set(paths)
    assert any(p.startswith("docker/") for p in paths), paths
    missing = [p for p in paths if "*" not in p and not (REPO_ROOT / p).is_file()]
    assert not missing, f"the hardened smoke test's filter names files that are gone: {missing}"
    assert "schedule" in triggers(load(WORKFLOWS / "hardened-smoke-test.yml")), "the weekly run covers the rest"


def test_fan_out_dispatches_only_workflows_that_exist_and_names_their_branches() -> None:
    ci = load(WORKFLOWS / "ci.yml")
    assert "scripts/ci/dispatch_satellites.sh" in str(ci["jobs"]["fan-out"]["steps"])
    script = (WORKFLOWS.parents[1] / "scripts/ci/dispatch_satellites.sh").read_text(encoding="utf-8")
    lists = {name: set(body.split()) for name, body in FANOUT_BASE_LISTS.findall(script)}
    assert set(lists) == {"main_only", "main_or_release", "release_only"}, lists
    named = set().union(*lists.values())
    assert named <= satellite_keys(), f"branch lists name non-satellites: {sorted(named - satellite_keys())}"
    for pin, source in (("pr_number", "PR_NUMBER"), ("head_sha", "HEAD_SHA"), ("base_sha", "BASE_SHA")):
        assert f'-f {pin}="${{{source}}}"' in script, f"fan-out does not pass {pin}"


def test_the_pins_are_validated_before_any_looked_up_fact_is_read() -> None:
    checked = 0
    for name in (*COORDINATOR_DISPATCHED, *(f"{k}.yml" for k in satellite_keys())):
        for job_name, job in (load(WORKFLOWS / name).get("jobs") or {}).items():
            assert unvalidated_reads(job) == [], f"{name}:{job_name} reads steps.pr before pr-context"
            checked += 1
    assert checked > 40


def test_a_dispatched_workflow_calls_pr_context_and_keys_its_group_on_the_pull_request() -> None:
    names = [*COORDINATOR_DISPATCHED, *(f"{k}.yml" for k in sorted(satellite_keys()))]
    for name in names:
        doc = load(WORKFLOWS / name)
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert "./.github/actions/pr-context" in text, f"{name} never validates its pins (pr-context)"
        group = (doc.get("concurrency") or {}).get("group", "") if isinstance(doc.get("concurrency"), dict) else ""
        if name in GLOBAL_GROUP:
            assert doc["concurrency"].get("cancel-in-progress") is False, f"{name}: a global group must never cancel"
            continue
        assert "inputs.pr_number" in group, f"{name}: concurrency group {group!r} is not keyed on the pull request"
        cancel = doc["concurrency"].get("cancel-in-progress")
        assert cancel in (
            "${{ inputs.pr_number != '' }}",
            False,
        ), f"{name}: cancel-in-progress {cancel!r} must cancel in PR mode or never"


def test_ci_is_dispatched_and_the_other_events_keep_their_groups() -> None:
    ci = load(WORKFLOWS / "ci.yml")
    group = ci["concurrency"]["group"]
    assert "push" not in group, "ci.yml has no push trigger: CI runs only on the landing stack"
    assert "github.event_name" not in group and "github.sha" not in group, "no push run, so no per-commit arm (#23060)"
    assert "github.ref" in group, "a stack run keys on its own ref"
    assert ci["concurrency"]["cancel-in-progress"] == "${{ inputs.pr_number != '' }}"
    assert "run-name" in ci and "inputs.head_sha" in ci["run-name"]


def test_ci_runs_on_a_stack_tip_without_a_pull_request_number() -> None:
    """#22843: pr_number is optional, head_sha and base_sha stay required, and pr-context gets the event and ref."""
    ci = load(WORKFLOWS / "ci.yml")
    inputs = dispatch_inputs(ci)
    assert not inputs["pr_number"].get("required"), "a stack run has no pull request number"
    assert inputs["head_sha"]["required"] is True and inputs["base_sha"]["required"] is True
    assert "stack/" in ci["run-name"] and "inputs.head_sha" in ci["run-name"], "a stack run is named by ref and sha"
    action = load(ACTIONS / "pr-context" / "action.yml")
    env = next(s for s in action["runs"]["steps"] if s.get("id") == "ctx")["env"]  # #22975: setup-gh runs first
    assert env["EVENT_NAME"].startswith("${{ github.event_name }}") and env["RUN_REF"] == "${{ github.ref }}"
    outputs = ci["jobs"]["changes"]["outputs"]
    assert outputs["is_stack"] == "${{ steps.pr.outputs.is-stack }}"
    assert "base_sha" in outputs and "is-stack" in action["outputs"]


def test_the_gates_are_always_and_read_the_looked_up_facts() -> None:
    ci = load(WORKFLOWS / "ci.yml")
    gates = [j for j in ci["jobs"].values() if any("gate-verdict" in str(s.get("uses")) for s in j.get("steps", []))]
    assert len(gates) == 9, f"{len(gates)} gate jobs"
    for job in gates:
        verdict = next(s for s in job["steps"] if "gate-verdict" in str(s.get("uses")))["with"]
        assert job["if"] == "${{ always() }}"
        assert verdict["admitted"] == "${{ needs.changes.outputs.admitted == 'true' }}"
        assert verdict["draft"] == "${{ needs.changes.outputs.draft == 'true' }}"


#: ci.yml jobs that hold a secret or run on a self-hosted runner. They run only when `changes` says `trusted`.
TRUSTED_ONLY_JOBS = (
    "run-code-quality",
    "run-frontend-test",
    "run-generated-types",
    "run-precommit",
    "fan-out",
)
#: Satellites that build and run containers: their work jobs wait for `pr-context`, which refuses an unmirrored fork head.
PR_CONTEXT_GATED_SATELLITES = {
    "co-located-smoke.yml": ("authz-and-selection", "colocated-stack"),
    "hardened-smoke-test.yml": ("hardened-smoke-test",),
}


def not_trusted_only(jobs: Dict[str, Any], names: Any = TRUSTED_ONLY_JOBS) -> List[str]:
    """The named jobs whose `if` does not require `needs.changes.outputs.trusted == 'true'`."""
    return [n for n in names if "needs.changes.outputs.trusted == 'true'" not in str(jobs[n].get("if", ""))]


def test_secret_bearing_and_self_hosted_jobs_run_only_for_a_trusted_head() -> None:
    ci = load(WORKFLOWS / "ci.yml")
    assert not_trusted_only(ci["jobs"]) == []
    trusted = ci["jobs"]["changes"]["outputs"]["trusted"]
    for part in ("same-repo == 'true'", "refs/heads/ci/pr-{0}", "github.sha == steps.pr.outputs.head-sha"):
        assert part in trusted, f"`trusted` lost {part!r}"


def test_the_changes_checkout_has_the_history_dorny_needs_for_a_base_sha() -> None:
    steps = load(WORKFLOWS / "ci.yml")["jobs"]["changes"]["steps"]
    checkout = next(st for st in steps if str(st.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["fetch-depth"] == 0


@pytest.mark.parametrize("name", sorted(PR_CONTEXT_GATED_SATELLITES))
def test_the_container_satellites_wait_for_pr_context(name: str) -> None:
    jobs = load(WORKFLOWS / name)["jobs"]
    for job in PR_CONTEXT_GATED_SATELLITES[name]:
        assert jobs[job]["needs"] == "pr-context", f"{name}:{job}"
        assert "needs.pr-context.result == 'success'" in jobs[job]["if"] and "!cancelled()" in jobs[job]["if"]


def test_the_gate_verdict_action_requires_admitted() -> None:
    declared = load(ACTIONS / "gate-verdict" / "action.yml")["inputs"]["admitted"]
    assert declared.get("required") is True and "default" not in declared


# --- known-bad controls: each way the contract breaks must be seen ---------------------------------------


def _doc(inputs: Dict[str, Any]) -> Dict[Any, Any]:
    return {True: {"workflow_dispatch": {"inputs": inputs}}}


def _spec(required: bool) -> Dict[str, Any]:
    return {"type": "string", "required": required}


def test_control_a_missing_a_renamed_and_a_mistyped_pin_are_caught() -> None:
    good = {pin: _spec(True) for pin in PINS}
    assert pin_problems(_doc(good), required=True) == []
    assert any(
        "head_sha" in p for p in pin_problems(_doc({k: v for k, v in good.items() if k != "head_sha"}), required=True)
    )
    renamed = {("base" if k == "base_sha" else k): v for k, v in good.items()}
    assert any("base_sha" in p for p in pin_problems(_doc(renamed), required=True))
    assert any(
        "not a string" in p
        for p in pin_problems(_doc({**good, "pr_number": {"type": "number", "required": True}}), required=True)
    )
    assert any("must be optional" in p for p in pin_problems(_doc(good), required=False))
    assert any("must be required" in p for p in pin_problems(_doc({pin: _spec(False) for pin in PINS}), required=True))


def test_control_a_step_reading_the_context_before_pr_context_is_caught() -> None:
    ctx = {"id": "pr", "uses": "./.github/actions/pr-context"}
    read = {"run": "echo ${{ steps.pr.outputs.number }}"}
    assert unvalidated_reads({"steps": [ctx, read]}) == []
    assert unvalidated_reads({"steps": [read, ctx]}) == ["0"]
    assert unvalidated_reads({"steps": [read]}) == ["0"]


def test_control_a_filter_key_without_a_file_and_a_file_without_a_key_are_both_visible() -> None:
    keys = satellite_keys()
    files = {p.stem for p in workflow_files(WORKFLOWS)}
    assert "no-such-workflow" not in files and ("no-such-workflow" in (keys | {"no-such-workflow"}) - files)
    assert (
        files - keys
    ), "control: most workflow files are not satellites, so a file with pins and no key would be a difference"


@pytest.mark.parametrize("name", ["ci.yml", "no-commit-trailers.yml", "pr-blocking-findings.yml"])
def test_control_the_required_context_workflows_are_in_the_dispatched_set(name: str) -> None:
    assert name in COORDINATOR_DISPATCHED


def test_control_a_job_without_the_trusted_condition_is_caught() -> None:
    jobs = {
        "a": {"if": "${{ needs.changes.outputs.ready == 'true' }}"},
        "b": {"if": "${{ needs.changes.outputs.trusted == 'true' }}"},
        "c": {},
    }
    assert not_trusted_only(jobs, ("a", "b", "c")) == ["a", "c"]
