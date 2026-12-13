# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The main sync leaves a PR alone while a running or green stack run tests its head (#23045).

stack-land tests PRs on a ``stack/<id>`` branch (main plus each PR head). That run's head SHA is the stack tip,
so the per-head lookup of #22884 never sees it, and a sync after a landing moved every stacked PR's head: the
stack was refused (head moved) and its green run thrown away.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import pytest
from repo_tests.branch_sync_19548_test import HEAD_SHA, REPO, Api, Runner, _git, _sync, _target, bs, core

TIP = "c" * 40
RUNS = f"/repos/{REPO}/actions/workflows/ci.yml/runs"


def _stack_run(status: str, conclusion: Optional[str] = None, branch: str = "stack/20261211-0103") -> dict:
    return {"id": 9, "status": status, "conclusion": conclusion, "head_branch": branch, "head_sha": TIP}


def _api(*stack_runs: Dict[str, Any]) -> Api:
    """No run at the PR head itself; the dispatched-run listing carries the stack runs."""
    return Api(
        [
            ("GET", f"{RUNS}?event=workflow_dispatch", (200, {"workflow_runs": list(stack_runs)})),
            ("GET", RUNS, (200, {"workflow_runs": []})),
        ]
    )


def _git_where(contained: bool) -> Runner:
    runner = _git()
    runner.answers.insert(0, (("merge-base", "--is-ancestor"), (0, "") if contained else (1, "")))
    return runner


@pytest.mark.parametrize("run", [_stack_run("queued"), _stack_run("in_progress"), _stack_run("completed", "success")])
def test_a_pr_inside_a_running_or_green_stack_run_is_not_synced(run: Dict[str, Any]) -> None:
    runner = _git_where(contained=True)
    outcome, detail = _sync(runner, _api(run), _target(labels=(core.LABEL_LAND_NEXT,)))
    assert outcome == core.CI_HELD and "stack run 9 on stack/20261211-0103" in detail
    assert ("merge-base", "--is-ancestor", HEAD_SHA, TIP) in runner.calls
    assert not runner.ran("checkout") and not runner.ran("merge", "--no-ff") and not runner.ran("push")


@pytest.mark.parametrize(
    "run, contained",
    [
        (_stack_run("completed", "failure"), True),
        (_stack_run("completed", "cancelled"), True),
        (_stack_run("in_progress"), False),
        (_stack_run("in_progress", branch="issue-1-x"), True),
    ],
)
def test_a_failed_cancelled_unrelated_or_non_stack_run_still_syncs(run: Dict[str, Any], contained: bool) -> None:
    runner = _git_where(contained)
    assert _sync(runner, _api(run), _target(labels=(core.LABEL_LAND_NEXT,)))[0] == core.SYNCED
    assert runner.ran("push")


def test_the_stack_runs_are_listed_once_per_sync_run() -> None:
    api, runner = _api(_stack_run("completed", "failure")), _git_where(contained=True)
    syncer = bs.Syncer(bs.Git(runner), bs.SyncApi(api, sleep=lambda _: None, upsert=api.upsert), "main")
    for _ in range(3):
        syncer.held_by_ci(HEAD_SHA)
    listed: List[Tuple[str, str, Any]] = [c for c in api.calls if "event=workflow_dispatch" in c[1]]
    assert len(listed) == 1


def test_an_unknown_tip_commit_holds_nothing() -> None:
    """``merge-base --is-ancestor`` exits 128 for a commit the clone lacks: the PR syncs as before."""
    runner = _git()
    runner.answers.insert(0, (("merge-base", "--is-ancestor"), (128, "fatal: Not a valid commit name")))
    assert not bs.Git(runner).contains(HEAD_SHA, TIP)


def test_a_newer_failed_run_on_the_same_stack_is_not_masked_by_an_older_green_one() -> None:
    green = dict(_stack_run("completed", "success"), id=1, created_at="2026-12-11T01:00:00Z")
    red = dict(_stack_run("completed", "failure"), id=2, created_at="2026-12-11T02:00:00Z")
    assert not core.stack_hold_reason([green, red], lambda _tip: True)
    assert core.stack_hold_reason([red, dict(green, created_at="2026-12-11T03:00:00Z")], lambda _tip: True)
