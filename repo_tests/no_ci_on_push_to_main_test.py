# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""CI runs only on the landing stack: no check or guard listens to a push to main (owner rule 2026-12-09).

A push to main, a main-to-branch sync and a release start no CI. Every workflow that still has a `push` trigger is
post-merge automation (not CI) and is listed below with the reason; a new one must be added here with its reason, so a
check can never drift back onto a main push. The checks that used to run after a merge run on the stack instead:
ci.yml's `fan-out` dispatches the path-filtered satellites for a stack run (.github/filters/satellite-paths*.yml), so
the filter keys, not a `push.paths` list, decide what a landing runs.
"""

from __future__ import annotations

from typing import Any, Dict

from repo_tests._pr_dispatch import FILTERS, WORKFLOWS, load, triggers, workflow_files

#: The workflows allowed a `push` trigger, and why each is automation rather than CI.
POST_MERGE_AUTOMATION: Dict[str, str] = {
    "sync-branches-with-main.yml": "merges main into the land-next branches with a `[skip ci]` head; starts no CI",
    "self-hosted-runner-health.yml": "runner outage probe; reports the pool, tests nothing",
    "ci-dispatch-watchdog.yml": "watches for stuck dispatches and runs that never started",
    "issue-landing-notes.yml": "comments on the issues a merged PR closed",
    "repin-reach-floors.yml": "opens one PR that re-pins reach floors main outgrew; never merges",
    "repin-size-ceilings.yml": "opens one PR that lowers file-size ceilings main moved under; never merges",
    "release-eligible.yml": "publishes release eligibility from the stack run that verified the pushed tree",
    "ci-image-mirror.yml": "mirrors the CI base images to the registry; publishes, tests nothing",
    "autoresearch-image.yml": "builds and publishes the experiment image",
    "pages.yml": "publishes the documentation site",
    "wiki.yml": "publishes the generated wiki (its build check also runs from the stack's fan-out)",
    "release.yml": "release plumbing: push to the release branch",
    "image-sign.yml": "signs release images on a version tag",
    "train-content-gate.yml": (
        "`train-landed`: after a train's merge commit lands, checks what the train changed reached main byte-identical "
        "(`train_content_gate.py --landed`, #20406). It reads the real merge commit (two parents, `^1` main before, `^2` "
        "the train tip), which exists only once GitHub merges, so a stack tip cannot stand in for it; a correctness check "
        "of the landed tree, not CI of a PR. Its pre-landing `train-content` job still runs from the stack fan-out"
    ),
}

#: Checks that had a push trigger before the rule; each now runs through the stack fan-out or ci.yml itself.
FORMER_PUSH_CHECKS = (
    "actionlint", "ansible-file-references", "ansible-role-facts-test", "company-os-contract",
    "company-os-workflow-e2e", "constraint-drift", "coverage", "docs-liquid-tags", "duplication-guard",
    "frontend-codegen-drift", "frontend-typecheck-regression", "hardened-smoke-test", "import-hermeticity-sweep",
    "llm-optimization-real-torch", "marker-tests", "mcp-dxt-pack", "phase_validation", "pr-merge-conflict-gate",
    "ratchet-base-guard", "slm-migration-gate", "slm-postgres-copy", "ssot-coverage",
    "trajectory-eval", "ci",
)  # fmt: skip


def _push(doc: Dict[Any, Any]) -> Any:
    return triggers(doc).get("push")


def test_only_listed_post_merge_automation_has_a_push_trigger() -> None:
    pushing = {p.name for p in workflow_files() if "push" in triggers(load(p))}
    assert pushing == set(POST_MERGE_AUTOMATION), (
        f"unlisted: {sorted(pushing - set(POST_MERGE_AUTOMATION))}; listed but no push: "
        f"{sorted(set(POST_MERGE_AUTOMATION) - pushing)}"
    )


def test_the_listed_automation_names_a_reason_and_no_listed_name_is_a_former_check() -> None:
    assert all(reason.strip() for reason in POST_MERGE_AUTOMATION.values())
    assert not {n for n in FORMER_PUSH_CHECKS if f"{n}.yml" in POST_MERGE_AUTOMATION}


def test_no_former_push_check_listens_to_a_push() -> None:
    checked = 0
    for name in FORMER_PUSH_CHECKS:
        doc = load(WORKFLOWS / f"{name}.yml")
        assert _push(doc) is None and "push" not in triggers(doc), f"{name}.yml listens to a push"
        checked += 1
    assert checked == len(FORMER_PUSH_CHECKS) >= 24


def test_ci_has_no_push_trigger_and_keeps_its_dispatch_and_merge_group() -> None:
    events = triggers(load(WORKFLOWS / "ci.yml"))
    assert "push" not in events and {"workflow_dispatch", "merge_group"} <= set(events)


def test_the_satellite_filter_keys_still_map_to_workflow_files() -> None:
    keys = set(load(FILTERS / "satellite-paths.yml")) | set(load(FILTERS / "satellite-paths-ignore.yml"))
    assert len(keys) >= 25, f"the filters hold {len(keys)} keys; the parse found almost nothing"
    assert not {k for k in keys if not (WORKFLOWS / f"{k}.yml").is_file()}


def test_the_stack_fan_out_dispatches_the_satellites() -> None:
    fan_out = load(WORKFLOWS / "ci.yml")["jobs"]["fan-out"]
    assert "is_stack == 'true'" in fan_out["if"], "a stack run must dispatch the path-filtered satellites"
    changes = load(WORKFLOWS / "ci.yml")["jobs"]["changes"]["steps"]
    for step_id in ("sat_paths", "sat_ignore"):
        (step,) = [s for s in changes if s.get("id") == step_id]
        assert "is-stack == 'true'" in step["if"], f"{step_id} must read a stack's paths too"
