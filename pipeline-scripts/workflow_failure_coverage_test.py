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
from scheduled_failure_report_test import FakeApi, ago, do_sweep, make_client, own_issue, run

PUSH_MAIN = mod.RunQuery("push", "main")
ISSUES = mod.RunQuery("issues")


def ev(run_id: int, conclusion: str, created: str, event: str, branch: str = "main") -> Dict[str, Any]:
    return {**run(run_id, conclusion, created), "event": event, "head_branch": branch}


class EventApi(FakeApi):
    """A ``FakeApi`` whose run listings honour the ``event`` and ``branch`` filters; it also lists tags and quota."""

    tags: List[str] = []
    remaining: Any = None
    limited = False

    def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
        if method == "GET" and path == "/rate_limit":
            self.calls.append((method, path, payload))
            return 200, {"resources": {"core": {"remaining": self.remaining}}} if self.remaining is not None else {}
        if method == "GET" and "/git/matching-refs/tags/v" in path:
            self.calls.append((method, path, payload))
            return 200, [{"ref": f"refs/tags/{name}"} for name in self.tags] if "page=1" in path else []
        if method == "GET" and "/runs?" in path:
            self.calls.append((method, path, payload))
            if self.limited:
                return 403, {"message": "API rate limit exceeded"}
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


def test_the_newest_tag_is_found_by_version_and_not_crowded_out_by_feature_pushes() -> None:
    feature = [ev(20 + i, "failure", f"2026-12-0{1 + i}T00:00:00Z", "push", f"issue-{i}-x") for i in range(6)]
    tag_run = ev(8, "failure", "2026-07-17T18:00:00Z", "push", "v0.10.0")
    api = EventApi({"sign.yml": [*feature, tag_run, ev(9, "success", "2026-06-01T00:00:00Z", "push", "v0.9.0")]})
    api.tags = ["v0.10.0", "v0.9.0", "v0.2.1"]
    outcomes, errors = do_sweep(api, workflows=watch("sign.yml", mod.TAG_QUERY))
    assert errors == [] and [(o.state, o.action) for o in outcomes] == [("failing", "open")]
    assert "branch=v0.10.0" in api.listings()[0] and len(api.listings()) == 1


def test_the_tag_lookup_is_one_call_per_sweep_and_no_tag_means_no_stream() -> None:
    api = EventApi({"a.yml": [], "b.yml": []})
    workflows = [*watch("a.yml", mod.TAG_QUERY), *watch("b.yml", mod.TAG_QUERY)]
    outcomes, _ = do_sweep(api, workflows=workflows)
    assert [o.action for o in outcomes] == ["none", "none"]
    assert api.count("/git/matching-refs/") == 1 and api.listings() == []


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
        mod.TAG_QUERY,
        ISSUES,
        mod.RunQuery("issue_comment"),
    )
    dispatch_only = mod.run_queries({"workflow_dispatch": None, "pull_request": None})
    assert dispatch_only == (mod.RunQuery("workflow_dispatch", "main"),)
    assert mod.run_queries({"workflow_run": {"workflows": ["x"]}}) == (mod.RunQuery("workflow_run", "main"),)
    review = {"pull_request_review": None, "pull_request_review_comment": None, "workflow_call": None}
    assert mod.run_queries(review) == ()
    assert mod.run_queries("pull_request") == ()


def test_trackers_opened_under_the_old_title_are_still_found_by_marker() -> None:
    body = iss.REPORT_MARKER.format(file="old.yml")
    old = {"number": 41, "title": "Scheduled workflow failing: Old (old.yml)", "body": body}
    assert iss.build_targets([old], ["old.yml"]).own["old.yml"]["number"] == 41


def test_a_cron_workflow_whose_schedule_never_fired_is_never_fired_even_with_a_passing_dispatch() -> None:
    dispatch = mod.RunQuery("workflow_dispatch", "main")
    runs = [ev(30, "success", "2026-12-04T10:00:00Z", "workflow_dispatch")]
    wf = [mod.ScheduledWorkflowFile("cron.yml", "cron", (mod.SCHEDULE_QUERY, dispatch))]
    old = do_sweep(EventApi({"cron.yml": runs}, created={"cron.yml": ago(30)}), workflows=wf)[0]
    new = do_sweep(EventApi({"cron.yml": runs}, created={"cron.yml": ago(1)}), workflows=wf)[0]
    assert [(o.state, o.action) for o in old] == [("never-fired", "open")]
    assert [(o.state, o.action) for o in new] == [("passing", "none")]


def many(count: int) -> Tuple[Dict[str, List[Dict[str, Any]]], List[mod.ScheduledWorkflowFile]]:
    runs = {f"w{i:02}.yml": [ev(100 + i, "failure", "2026-12-04T10:00:00Z", "push")] for i in range(count)}
    return runs, [mod.ScheduledWorkflowFile(file, file, (PUSH_MAIN,)) for file in runs]


def test_a_sweep_opens_at_most_the_cap_of_new_trackers_and_the_next_one_takes_the_rest() -> None:
    runs, workflows = many(12)
    first, _ = do_sweep(EventApi(runs), workflows=workflows)
    assert [o.action for o in first].count("open") == mod.MAX_NEW_ISSUES == 10
    deferred = [o.file for o in first if o.action == "deferred"]
    assert deferred == ["w10.yml", "w11.yml"]
    trackers = [own_issue(40 + i, 100 + i, f"w{i:02}.yml") for i in range(10)]
    second, _ = do_sweep(EventApi(runs, trackers), workflows=workflows)
    assert [(o.file, o.action) for o in second if o.action == "open"] == [("w10.yml", "open"), ("w11.yml", "open")]


def test_a_sweep_below_the_quota_floor_does_not_start() -> None:
    runs, workflows = many(2)
    api = EventApi(runs)
    api.remaining = mod.MIN_RATE_REMAINING - 1
    outcomes, errors = do_sweep(api, workflows=workflows)
    assert outcomes == [] and "sweep skipped" in errors[0] and api.listings() == [] and api.writes() == []


def test_consecutive_rate_limit_refusals_end_the_sweep() -> None:
    runs, workflows = many(8)
    api = EventApi(runs)
    api.limited = True
    outcomes, errors = do_sweep(api, workflows=workflows)
    assert outcomes == [] and len(api.listings()) == mod.MAX_RATE_ERRORS
    assert any(e.startswith("aborted") for e in errors)


class JobsLimitedApi(EventApi):
    """Run listings succeed; the jobs call is refused for quota (403), as the second call of a workflow."""

    def run_jobs(self, run_id: int) -> List[Dict[str, Any]]:
        raise mod.WatchdogApiError("cannot list jobs: rate limited", 403)


class AgeLimitedApi(EventApi):
    """Run listings are empty; the workflow-age read is refused for quota (403)."""

    def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
        if method == "GET" and "/runs?" not in path and "/actions/workflows/" in path:
            self.calls.append((method, path, payload))
            return 403, {"message": "API rate limit exceeded"}
        return super().request(method, path, payload)


def test_a_refusal_from_the_jobs_call_counts_toward_the_abort_streak() -> None:
    runs, workflows = many(8)
    outcomes, errors = do_sweep(JobsLimitedApi(runs), workflows=workflows)
    assert outcomes == [] and sum("cannot list jobs" in e for e in errors) == mod.MAX_RATE_ERRORS
    assert any(e.startswith("aborted") for e in errors)


def test_a_refusal_from_the_workflow_age_read_counts_toward_the_abort_streak() -> None:
    api = AgeLimitedApi({f"w{i}.yml": [] for i in range(8)})
    workflows = [mod.ScheduledWorkflowFile(f, f) for f in api.runs]  # cron workflows: the only ones dated by age
    outcomes, errors = do_sweep(api, workflows=workflows)
    assert outcomes == [] and any(e.startswith("aborted") for e in errors)


def test_a_success_between_refusals_resets_the_abort_streak() -> None:
    runs, workflows = many(6)

    class Alternating(EventApi):
        def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
            if method == "GET" and "/runs?" in path:
                self.limited = len(self.listings()) % 2 == 0
            return super().request(method, path, payload)

    outcomes, errors = do_sweep(Alternating(runs), workflows=workflows)
    assert not any(e.startswith("aborted") for e in errors) and len(outcomes) == 3 and len(errors) == 3


def test_a_tag_listing_cut_at_the_page_cap_is_reported() -> None:
    class FullPages(EventApi):
        def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
            if method == "GET" and "/git/matching-refs/tags/v" in path:
                self.calls.append((method, path, payload))
                return 200, [{"ref": f"refs/tags/v0.{i}.0"} for i in range(100)]
            return super().request(method, path, payload)

    api = FullPages({"sign.yml": []})
    client = make_client(api)
    assert client.newest_tag_name() is not None and any("full pages" in p for p in client.problems)
    assert api.count("/git/matching-refs/") == mod.MAX_TAG_PAGES
