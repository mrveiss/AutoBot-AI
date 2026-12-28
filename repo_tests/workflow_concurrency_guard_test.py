# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every pull-request-triggered workflow must cancel its superseded runs (#14434).

Without a ``concurrency`` group, a push leaves its predecessors queued. They can
never affect anything - nothing reads the result of a run for a commit that is no
longer the branch tip - but each one still checks out and fetches its actions.

Measured before the fix: 260 queued runs, of which 42 of a 271-run sample were for
superseded commits. During GitHub's 2026-08-17 archive-download degradation that
wasted load stopped being merely slow and became *failures* on unrelated pull
requests (#14444), because each redundant job made its own attempt against an
endpoint returning errors.

Three workflows are deliberately exempt, and the exemption is by name with its
reason attached rather than a silent allowlist - a bare list of filenames is how
an exemption outlives the thing that justified it.

#15302: a required-context shim needs TWO edits - the workflow, and its entry in
DELIBERATELY_EXEMPT - and nothing pointed the author of the first at the second.
#15300 landed the first half only, and this guard failed on every pull request
against the base branch until someone traced the assertion back here by hand. The
failure message below now names the second edit directly, so the next shim's
author reads it there instead of rediscovering it under time pressure.
"""

from pathlib import Path

import pytest
from repo_tests._paths import repo_root

yaml = pytest.importorskip("yaml", reason="PyYAML needed to parse the workflows")

REPO_ROOT = repo_root()
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"

# Empty since #18208 deleted the five required-context shims. They were exempt because a shim
# is SKIPPED by its own `if:` whenever the real suite runs instead, so a superseded run that
# took the shim down with it left the context unreported and the pull request blocked (#13405,
# #14353). There is no shim now: every required context is published by an `if: always()`
# gate in ci.yml, which sits in ci.yml's own concurrency group like any other job.
DELIBERATELY_EXEMPT: dict[str, str] = {}


def _triggers(doc: dict) -> dict:
    """Return the workflow's ``on:`` block.

    YAML 1.1 resolves the bare key ``on`` to the boolean ``True``, so ``doc["on"]``
    raises and ``doc.get("on", {})`` silently returns nothing - which would make
    every assertion below vacuous while the test still passed.
    """
    return doc.get(True) or doc.get("on") or {}


def _pull_request_workflows():
    for path in sorted(WORKFLOW_DIR.glob("*.yml")):
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:  # a malformed workflow is a different test's problem
            continue
        # Since #20825 a pull request reaches a workflow by dispatch: the ones taking the `pr_number` pin.
        dispatch = _triggers(doc).get("workflow_dispatch")
        if "pull_request" in _triggers(doc) or "pr_number" in ((dispatch or {}).get("inputs") or {}):
            yield path, doc


def test_the_scan_actually_finds_workflows():
    """A glob that matched nothing would make the guard below assert nothing."""
    found = list(_pull_request_workflows())

    assert len(found) >= 20, (
        f"only {len(found)} pull_request-triggered workflow(s) matched - the scan is "
        "no longer bound to the workflows it is meant to guard"
    )


def test_every_exemption_still_names_a_real_workflow():
    """An allowlist entry naming a moved or renamed file exempts nothing, silently."""
    for name in DELIBERATELY_EXEMPT:
        assert (WORKFLOW_DIR / name).is_file(), (
            f"{name} is exempt from the concurrency requirement but no longer exists. "
            "A stale exemption is invisible: it stops applying without failing."
        )


@pytest.mark.parametrize(
    "path",
    [pytest.param(p, id=p.name) for p, _ in _pull_request_workflows()],
)
def test_a_pull_request_workflow_cancels_superseded_runs(path):
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    concurrency = doc.get("concurrency")

    if path.name in DELIBERATELY_EXEMPT:
        assert concurrency is None, (
            f"{path.name} is exempt because it {DELIBERATELY_EXEMPT[path.name]}. "
            "It now declares a concurrency group, which reintroduces that deadlock."
        )
        return

    assert concurrency, (
        f"{path.name} triggers on pull_request with no `concurrency:` group, so every "
        "push leaves its predecessors queued. Each redundant run still fetches its "
        "actions (#14434, #14444). If this is deliberate -- a required-context shim "
        "that must survive a superseded run rather than be cancelled with it, the "
        f"same shape as {sorted(DELIBERATELY_EXEMPT)} -- the fix is a SECOND edit, "
        f"not a maybe: add {path.name!r} to DELIBERATELY_EXEMPT above with the reason "
        "(#15302). Adding the workflow alone is what left this guard red on every "
        "pull request last time (#15300)."
    )
    assert concurrency.get("group"), f"{path.name}: concurrency group is empty"


# Workflows that trigger on pull_request AND push, and cancel unconditionally, so
# a merge to the base branch cancels the previous merge's verification (#13432).
#
# #14434 found and fixed twelve workflows with no concurrency group at all, and
# along the way flagged sixteen more that DID have one but cancelled unconditionally
# - a RATCHET (`UNGUARDED_BASE_BRANCH_CANCEL`) recorded all sixteen because they
# could not all be fixed in one change. #14450 fixed the last of them: every one now
# guards `cancel-in-progress` on `github.event_name == 'pull_request'`, so a
# base-branch push run is never cancelled by the next one - PR-run superseding,
# which is correct and saves the singleton runner, is unaffected. With zero
# offenders left, the ratchet's allowlist has nothing left to name, so this is now
# a permanent zero-tolerance guard instead: any workflow reintroducing the
# unconditional idiom fails here immediately, rather than accumulating until the
# next audit finds it.
#
# SCOPED BY DESIGN, and the scope is narrower than the defect. Everything below
# filters through `_pull_request_workflows()` first, so a workflow with the same
# collision shape but NO pull_request trigger is structurally invisible to this
# guard - `coverage.yml` (push + schedule) is exactly that, and its own comment
# claims the figure "tracks what actually landed" while two merges inside its ~35
# minute window cancel each other. Stating the scope because a guard narrower than
# its subject otherwise reads as coverage of the whole subject. That case is
# tracked on #14450 rather than silently absent.
#
# It was not a style nit. Seven of the ten required contexts were produced by the
# sixteen - api-wiring, code-quality, smoke-test (docker-smoke-test), migration-gate,
# startup-import-smoke, verify-generated-types, and "Unit & Integration Tests"
# (frontend-test) - so on a busy day the base branch was verified by whichever merge
# happened not to be superseded. #13432 measured exactly that for ci.yml: of 39
# completed base runs, 26 were cancelled and NONE succeeded. ci.yml was fixed first;
# the sixteen followed under #14434 and #14450.
def _cancels_base_branch_runs_unguarded(path: Path, doc: dict) -> bool:
    if "push" not in _triggers(doc):
        return False
    return (doc.get("concurrency") or {}).get("cancel-in-progress") is True


def test_base_branch_cancellation_does_not_spread():
    """Zero-tolerance: no pull_request workflow may cancel base-branch runs.

    #14450 fixed the last of sixteen workflows that cancelled unconditionally.
    A new offender - e.g. copying `cancel-in-progress: true` from a neighbour -
    must fail here, not accumulate until the next audit finds it.
    """
    offenders = {path.name for path, doc in _pull_request_workflows() if _cancels_base_branch_runs_unguarded(path, doc)}

    assert not offenders, (
        f"{sorted(offenders)} trigger on push and cancel unconditionally, so a merge "
        "cancels the previous merge's verification (#13432). Guard cancel-in-progress "
        "on `inputs.pr_number != ''` (the pull request mode)."
    )


def test_reusable_gate_bodies_declare_no_workflow_level_concurrency():
    """#18208 / #18558: ci.yml's group is the ONE concurrency block.

    A `_gate-*.yml` body is called from ci.yml. A workflow-level `concurrency:` inside it keyed on
    `github.workflow` / `github.ref` resolves to the CALLER's values -- the same group as ci.yml's --
    and a run waiting on its own caller's group never starts. Seven workflows used to carry a
    byte-similar block; bodies must not bring one back.
    """
    bodies = sorted(WORKFLOW_DIR.glob("_gate-*.yml"))
    assert len(bodies) >= 10, f"only {len(bodies)} reusable bodies found: the scan is not bound to them"
    offenders = [p.name for p in bodies if "concurrency" in (yaml.safe_load(p.read_text(encoding="utf-8")) or {})]
    assert not offenders, f"{offenders} declare a workflow-level concurrency group; ci.yml owns it"


def test_the_concurrency_block_exists_once_in_ci():
    doc = yaml.safe_load((WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8"))
    assert doc["concurrency"]["cancel-in-progress"] == "${{ inputs.pr_number != '' }}"


# --- #22542: dispatch-lane groups, push/schedule groups, cron stagger, fan-out fan-in ---------------------------


def _doc(name: str) -> dict:
    return yaml.safe_load((WORKFLOW_DIR / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["dispatch-generated-types.yml"])
def test_a_dispatch_lane_group_is_keyed_on_the_pull_request(name):
    """Dispatches on one ref (main) for different pull requests must not share a group."""
    doc = _doc(name)
    assert "pr_number" in (_triggers(doc)["workflow_dispatch"].get("inputs") or {})
    assert "inputs.pr_number" in doc["concurrency"]["group"]


@pytest.mark.parametrize("name", ["coverage.yml", "autoresearch-image.yml", "visual-regression.yml"])
def test_a_push_run_and_a_schedule_run_never_share_a_group(name):
    group = _doc(name)["concurrency"]["group"]
    assert "github.event_name" in group and "github.sha" in group
    assert "github.ref " not in group and "github.ref}" not in group


STAGGERED = [
    "coverage",
    "scheduled-security",
    "branch-cleanup",
    "company-os-workflow-e2e",
    "scheduled-cold-cache-canary",
    "scheduled-precommit",
    "import-hermeticity-sweep",
    "repin-reach-floors",
    "scheduled-migration-gate",
    "dependabot-close-stale",
]


MIN_CRON_GAP = 20


def _cron_starts_too_close(starts: list[int]) -> bool:
    """True when two starts (minutes of day) coincide or sit under MIN_CRON_GAP apart, midnight wrap included."""
    ordered = sorted(starts)
    gaps = [b - a for a, b in zip(ordered, ordered[1:])]
    gaps.append(ordered[0] + 24 * 60 - ordered[-1])
    return len(ordered) != len(set(ordered)) or min(gaps) < MIN_CRON_GAP


def test_the_nightly_cron_burst_is_staggered():
    """No two of the heavy nightly workflows start in the same twenty minutes."""
    starts = []
    for name in STAGGERED:
        cron = _triggers(_doc(f"{name}.yml"))["schedule"][0]["cron"].split()
        starts.append(int(cron[1]) * 60 + int(cron[0]))
    assert not _cron_starts_too_close(starts), f"cron starts (minutes of day) too close: {sorted(starts)}"


@pytest.mark.parametrize(
    "starts, too_close",
    [
        ([120, 135, 200], True),  # two starts 15 minutes apart
        ([120, 120, 200], True),  # identical starts
        ([23 * 60 + 55, 5], True),  # 23:55 -> 00:05 wraps around midnight in ten minutes
        ([120, 140, 200], False),  # exactly twenty minutes is allowed
        ([5, 23 * 60 + 45], False),  # wrap interval is exactly twenty minutes
    ],
)
def test_the_cron_spacing_check_fires_on_a_violation_and_not_on_a_conforming_set(starts, too_close):
    assert _cron_starts_too_close(starts) is too_close


def test_the_nightly_coverage_has_no_push_run_to_skip_for():
    """Owner rule 2026-12-09: no CI on a push to main, so coverage is the nightly, a manual dispatch, and the stack fan-out dispatch (#22910)."""
    doc = _doc("coverage.yml")
    assert "push" not in _triggers(doc) and "schedule" in _triggers(doc)
    assert "already-covered" not in doc["jobs"] and "verified" not in doc["jobs"]
    assert "needs" not in doc["jobs"]["coverage-shard"]
    assert "skipped" in doc["jobs"]["coverage-report"]["if"]


def test_main_and_merge_group_pre_commit_runs_cover_the_pushed_range_not_the_tree():
    gate = _doc("_gate-precommit.yml")
    step = next(s for s in gate["jobs"]["precommit-config"]["steps"] if s.get("name", "").startswith("Run pre-commit"))
    assert "PUSH_BEFORE_SHA" in step["env"] and "scripts/ci/precommit_scope.sh" in step["run"]
    assert gate["jobs"]["precommit-config"]["timeout-minutes"] == 30


def test_ci_fan_out_delegates_to_the_script_that_skips_satellites_already_dispatched():
    steps = _doc("ci.yml")["jobs"]["fan-out"]["steps"]
    assert any(s.get("run") == "scripts/ci/dispatch_satellites.sh" for s in steps)
    script = (REPO_ROOT / "scripts" / "ci" / "dispatch_satellites.sh").read_text(encoding="utf-8")
    assert "already_dispatched" in script and "event=workflow_dispatch" in script


SATELLITE_RUN_NAME = "format('PR #{0} @ {1}', inputs.pr_number, inputs.head_sha)"


def _run_name_lacks_pr_and_head(run_name: str) -> bool:
    """True unless the run-name is the `PR #<number> @ <head sha>` identity the fan-out lookup matches on."""
    return SATELLITE_RUN_NAME not in str(run_name)


@pytest.mark.parametrize(
    "run_name, lacks",
    [
        ("${{ github.workflow }}", True),
        ("${{ inputs.head_sha }}", True),  # head only: no PR number
        ("${{ format('PR #{0}', inputs.pr_number) }}", True),  # PR only: no head
        (f"${{{{ inputs.pr_number && {SATELLITE_RUN_NAME} || github.workflow }}}}", False),
    ],
)
def test_the_satellite_run_name_check_fires_on_a_missing_field_and_not_on_the_full_identity(run_name, lacks):
    assert _run_name_lacks_pr_and_head(run_name) is lacks


def test_every_satellite_names_its_run_by_pull_request_and_head_so_the_fan_out_can_find_it():
    from repo_tests._pr_dispatch import satellite_keys

    keys = satellite_keys()
    assert len(keys) >= 20
    missing = [k for k in sorted(keys) if _run_name_lacks_pr_and_head(_doc(f"{k}.yml").get("run-name", ""))]
    assert not missing, f"no PR/head run-name, so a re-run dispatches them again: {missing}"
