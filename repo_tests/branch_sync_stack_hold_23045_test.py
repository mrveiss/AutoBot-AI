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


@pytest.mark.parametrize(
    "run",
    [
        _stack_run("queued"),
        _stack_run("in_progress"),
        _stack_run("completed", "success"),
        _stack_run("completed"),  # finished, its conclusion not answered yet
    ],
)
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


def test_an_unknown_tip_commit_holds_nothing_and_is_logged(capsys) -> None:
    """``merge-base --is-ancestor`` exits 128 for a commit the clone lacks: the PR syncs as before."""
    runner = _git()
    runner.answers.insert(0, (("merge-base", "--is-ancestor"), (128, "fatal: Not a valid commit name")))
    assert not bs.Git(runner).contains(HEAD_SHA, TIP)
    assert "Not a valid commit name" in capsys.readouterr().out


def test_a_newer_failed_run_on_the_same_stack_is_not_masked_by_an_older_green_one() -> None:
    green = dict(_stack_run("completed", "success"), id=1, created_at="2026-12-11T01:00:00Z")
    red = dict(_stack_run("completed", "failure"), id=2, created_at="2026-12-11T02:00:00Z")
    assert not core.stack_hold_reason([green, red], lambda _tip: True)
    assert core.stack_hold_reason([red, dict(green, created_at="2026-12-11T03:00:00Z")], lambda _tip: True)


def _unlisted_green_run(created_at: str, *listed: Dict[str, Any]) -> Tuple[Runner, Api]:
    """A fetched stack whose green run only the lookup by its tip answers."""
    runner = _git_where(contained=True)
    runner.answers[:0] = [
        (("for-each-ref",), (0, "main\nissue-1-x\nstack/20261211-0103")),
        (("rev-parse", "--verify", "--quiet", "origin/stack/20261211-0103"), (0, TIP)),
    ]
    api = _api(*listed)
    green = dict(_stack_run("completed", "success"), created_at=created_at)
    api.routes.insert(0, ("GET", f"{RUNS}?head_sha={TIP}", (200, {"workflow_runs": [green]})))
    return runner, api


def test_an_abandoned_stack_older_than_the_listing_holds_nothing() -> None:
    other = dict(_stack_run("completed", "failure", branch="stack/20261212-0900"), head_sha="d" * 40)
    runner, api = _unlisted_green_run("2026-12-11T01:00:00Z", dict(other, created_at="2026-12-12T09:00:00Z"))
    assert _sync(runner, api, _target(labels=(core.LABEL_LAND_NEXT,)))[0] == core.SYNCED


def test_a_green_stack_run_missing_from_the_listing_is_found_by_the_stack_tip(capsys) -> None:
    runner, api = _unlisted_green_run("2026-12-11T01:00:00Z")

    assert _sync(runner, api, _target(labels=(core.LABEL_LAND_NEXT,)))[0] == core.CI_HELD
    assert not runner.ran("push")
    assert f"stack run 9 on stack/20261211-0103: completed/success at {TIP[:10]}" in capsys.readouterr().out


def test_a_listed_stack_tip_is_not_asked_for_again() -> None:
    runner = _git_where(contained=False)
    runner.answers[:0] = [
        (("for-each-ref",), (0, "stack/20261211-0103")),
        (("rev-parse", "--verify", "--quiet", "origin/stack/20261211-0103"), (0, TIP)),
    ]
    api = _api(_stack_run("completed", "failure"))
    _sync(runner, api, _target(labels=(core.LABEL_LAND_NEXT,)))
    assert not [call for call in api.calls if f"head_sha={TIP}" in call[1]]


def test_the_log_names_the_newest_run_of_each_stack_or_says_there_is_none() -> None:
    assert core.stack_run_lines([]) == ["no stack run is listed"]
    many = [dict(_stack_run("queued", branch=f"stack/{n:02}"), id=n) for n in range(12)]
    lines = core.stack_run_lines(many)
    assert len(lines) == 10 and lines[0].startswith("stack run 11 on stack/11: queued/None")
