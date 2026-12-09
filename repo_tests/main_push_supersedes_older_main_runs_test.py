# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A newer push to main cancels the superseded main runs of workflows needing no per-commit result (#22981).

A stack landing pushes 4-5 main commits back to back; each queued a full set of main workflows and starved the
runners. The workflows below cancel the run of an older main commit; ci.yml and ratchet-base-guard.yml key per
commit on purpose (#19283) and must NOT.
"""

import pytest
from repo_tests._paths import repo_root

yaml = pytest.importorskip("yaml", reason="PyYAML needed to parse the workflows")

WORKFLOW_DIR = repo_root() / ".github" / "workflows"
MAIN_PUSH_CANCEL = "github.event_name == 'push' && github.ref == 'refs/heads/main'"

SUPERSEDED_ON_MAIN_PUSH = [
    "actionlint",
    "ansible-file-references",
    "ansible-role-facts-test",
    "company-os-contract",
    "company-os-workflow-e2e",
    "constraint-drift",
    "docs-liquid-tags",
    "duplication-guard",
    "frontend-codegen-drift",
    "frontend-typecheck-regression",
    "hardened-smoke-test",
    "llm-optimization-real-torch",
    "mcp-dxt-pack",
    "phase_validation",
    "slm-migration-gate",
    "slm-postgres-copy",
    "ssot-coverage",
    "trajectory-eval",
    "train-content-gate",
    "self-hosted-runner-health",
    "pr-merge-conflict-gate",
]

# Per-commit on purpose (#19283), or they publish something consumed later / queue by design.
NEVER_CANCEL_ON_MAIN_PUSH = ["ci", "ratchet-base-guard"]


def _concurrency(name: str) -> dict:
    return yaml.safe_load((WORKFLOW_DIR / f"{name}.yml").read_text(encoding="utf-8"))["concurrency"]


def _push_run_cancels(name: str) -> bool:
    """Evaluate the cancel-in-progress expression for a push to main (no `inputs.pr_number`)."""
    cancel = _concurrency(name)["cancel-in-progress"]
    if isinstance(cancel, bool):
        return cancel
    return MAIN_PUSH_CANCEL in cancel or ("github.event_name != 'schedule'" in cancel)


@pytest.mark.parametrize("name", SUPERSEDED_ON_MAIN_PUSH)
def test_a_main_push_cancels_the_superseded_main_run(name):
    assert _push_run_cancels(name), f"{name}.yml does not cancel a superseded main-push run"


@pytest.mark.parametrize(
    "name", [n for n in SUPERSEDED_ON_MAIN_PUSH if n not in ("pr-merge-conflict-gate", "train-content-gate")]
)
def test_the_group_is_per_ref_so_two_main_pushes_collide(name):
    assert "github.ref" in _concurrency(name)["group"]


def test_train_content_gate_groups_main_pushes_by_ref_not_sha():
    group = _concurrency("train-content-gate")["group"]
    assert "github.ref" in group and "github.sha" not in group


@pytest.mark.parametrize("name", NEVER_CANCEL_ON_MAIN_PUSH)
def test_per_commit_workflows_do_not_cancel_on_a_main_push(name):
    cancel = _concurrency(name)["cancel-in-progress"]
    assert cancel in (False, "${{ inputs.pr_number != '' }}"), f"{name}.yml must key per commit on main (#19283)"
    assert not _push_run_cancels(name)
