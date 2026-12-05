# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fixture tests: the failure report judges every non-PR event, not only ``schedule`` (#22730).

The fake API answers a run listing from the ``event`` and ``branch`` filters of the request, as GitHub does,
so a failure on an event the report does not ask for is invisible to it, which is the defect under test.
"""

from __future__ import annotations

import urllib.parse
from typing import Any, Dict, List, Tuple

import scheduled_failure_issues as iss
import scheduled_failure_report as mod
from scheduled_failure_report_test import FakeApi, do_sweep, run

PUSH_MAIN = mod.RunQuery("push", "main")
ISSUES = mod.RunQuery("issues")


def ev(run_id: int, conclusion: str, created: str, event: str, branch: str = "main") -> Dict[str, Any]:
    return {**run(run_id, conclusion, created), "event": event, "head_branch": branch}


class EventApi(FakeApi):
    """A ``FakeApi`` whose run listings honour the ``event`` and ``branch`` filters."""

    def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
        if method == "GET" and "/runs?" in path:
            self.calls.append((method, path, payload))
            file = path.split("/actions/workflows/")[1].split("/runs")[0]
            query = urllib.parse.parse_qs(path.split("?", 1)[1])
            runs = [
                r
                for r in self.runs.get(file, [])
                if r["event"] == query["event"][0] and query.get("branch", [r["head_branch"]])[0] == r["head_branch"]
            ]
            return 200, {"workflow_runs": runs}
        return super().request(method, path, payload)

    def listings(self) -> List[str]:
        return [path for method, path, _ in self.calls if "/runs?" in path]


def watch(file: str, *queries: mod.RunQuery) -> List[mod.ScheduledWorkflowFile]:
    return [mod.ScheduledWorkflowFile(file, file.split(".")[0], tuple(queries))]


def test_a_failing_push_to_main_is_reported() -> None:
    api = EventApi({"ci.yml": [ev(1, "failure", "2026-12-04T10:00:00Z", "push")]})
    outcomes, errors = do_sweep(api, workflows=watch("ci.yml", PUSH_MAIN))
    assert errors == [] and [(o.state, o.action) for o in outcomes] == [("failing", "open")]
    assert api.writes()[0][2]["title"].startswith("Workflow failing: ci")


def test_the_same_failure_asked_as_a_schedule_only_sweep_is_invisible() -> None:
    api = EventApi({"ci.yml": [ev(1, "failure", "2026-12-04T10:00:00Z", "push")]})
    outcomes, _ = do_sweep(api, workflows=[mod.ScheduledWorkflowFile("ci.yml", "ci")])
    assert [(o.state, o.action) for o in outcomes] == [("never-run", "none")]


def test_a_failing_issues_event_is_reported() -> None:
    api = EventApi({"triage.yml": [ev(2, "failure", "2026-12-04T10:00:00Z", "issues")]})
    outcomes, errors = do_sweep(api, workflows=watch("triage.yml", ISSUES))
    assert errors == [] and [(o.state, o.action) for o in outcomes] == [("failing", "open")]


def test_a_failing_push_on_a_feature_branch_is_not_reported() -> None:
    api = EventApi({"ci.yml": [ev(3, "failure", "2026-12-04T10:00:00Z", "push", "issue-5-x")]})
    outcomes, _ = do_sweep(api, workflows=watch("ci.yml", PUSH_MAIN))
    assert [o.action for o in outcomes] == ["none"] and api.writes() == []


def test_a_passing_event_cannot_hide_a_failing_one() -> None:
    runs = [ev(4, "failure", "2026-12-04T10:00:00Z", "push"), ev(5, "success", "2026-12-05T10:00:00Z", "issues")]
    api = EventApi({"mix.yml": runs})
    outcomes, _ = do_sweep(api, workflows=watch("mix.yml", PUSH_MAIN, ISSUES))
    assert [(o.state, o.action) for o in outcomes] == [("failing", "open")]


def test_the_tracker_closes_only_when_every_event_passes() -> None:
    runs = [ev(6, "success", "2026-12-04T10:00:00Z", "push"), ev(7, "success", "2026-12-05T10:00:00Z", "issues")]
    tracker = {"number": 40, "id": 9040, "title": "own", "body": iss.REPORT_MARKER.format(file="mix.yml")}
    api = EventApi({"mix.yml": runs}, [{**tracker, "parent_issue_url": "https://x/issues/30"}])
    outcomes, _ = do_sweep(api, workflows=watch("mix.yml", PUSH_MAIN, ISSUES))
    assert [(o.state, o.action, o.issue) for o in outcomes] == [("passing", "close", 40)]


def test_a_tag_failure_is_one_stream_and_a_feature_push_is_not_a_tag() -> None:
    tags = mod.RunQuery("push")
    runs = [
        ev(8, "failure", "2026-07-17T18:00:00Z", "push", "v0.5.0"),
        ev(9, "failure", "2026-12-01T00:00:00Z", "push", "x"),
    ]
    api = EventApi({"sign.yml": runs})
    client = mod.SweepClient(api)
    assert [r["id"] for r in client.query_runs("sign.yml", tags)] == [8]


def test_a_workflow_with_no_cron_that_never_ran_is_not_an_error() -> None:
    api = EventApi({"ci.yml": []}, created={"ci.yml": "2026-01-01T00:00:00Z"})
    outcomes, errors = do_sweep(api, workflows=watch("ci.yml", PUSH_MAIN))
    assert [(o.state, o.action, o.note) for o in outcomes] == [("never-run", "none", "")] and errors == []
    assert not [path for method, path, _ in api.calls if path.endswith("/actions/workflows/ci.yml")]


def test_the_api_cost_is_one_small_listing_per_watched_event() -> None:
    api = EventApi({"w.yml": []})
    do_sweep(api, workflows=watch("w.yml", PUSH_MAIN, mod.RunQuery("push", "release"), ISSUES))
    assert len(api.listings()) == 3
    assert all("status=completed" in p and f"per_page={mod.RUNS_PER_QUERY}" in p for p in api.listings())
    assert mod.RUNS_PER_QUERY <= 10


def test_queries_are_derived_from_the_on_block() -> None:
    triggers = {"push": {"tags": ["v*"]}, "issues": None, "issue_comment": None, "workflow_dispatch": None}
    assert mod.run_queries(triggers) == (
        PUSH_MAIN,
        mod.RunQuery("push", "release"),
        mod.RunQuery("push"),
        ISSUES,
        mod.RunQuery("issue_comment"),
        mod.RunQuery("workflow_dispatch", "main"),
    )
    assert mod.run_queries({"pull_request": None, "workflow_call": None}) == ()
    assert mod.run_queries("pull_request") == ()


def test_trackers_opened_under_the_old_title_are_still_found_by_marker() -> None:
    body = iss.REPORT_MARKER.format(file="old.yml")
    old = {"number": 41, "title": "Scheduled workflow failing: Old (old.yml)", "body": body}
    assert iss.build_targets([old], ["old.yml"]).own["old.yml"]["number"] == 41
