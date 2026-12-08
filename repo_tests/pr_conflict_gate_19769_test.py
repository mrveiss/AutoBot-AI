# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19769 -- a conflicting PR fails CI at once: runs cancelled, ``no-merge-conflicts`` failure.

Pins the pure decisions in ``pr_conflict_gate_core`` and drives ``pr_conflict_gate``
through a recorded REST client.
"""

from __future__ import annotations

import importlib.util
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import yaml
from repo_tests._paths import repo_root

_SCRIPTS = repo_root() / "pipeline-scripts"
REPO = "owner/repo"
SHA = "b" * 40
OWN_RUN = 500
TIP = "c" * 40
CURRENT_MERGE = "d" * 40
OLD_MERGE = "e" * 40


def _load(name: str):
    sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


core = _load("pr_conflict_gate_core")
gate = _load("pr_conflict_gate")
gate_api = sys.modules["github_api"]


class FakeApi:
    """Answers GETs of one PR from a queue of bodies; records every mutation."""

    repository = REPO
    clock = staticmethod(time.monotonic)  # the client's clock, which run() reads

    def __init__(self, pulls: List[Dict[str, Any]], runs: Optional[List[Dict[str, Any]]] = None) -> None:
        self.pulls, self.runs, self.posts, self.statuses, self.gets = list(pulls), runs or [], [], [], 0

    def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
        if method == "GET" and "/pulls/" in path:
            self.gets += 1
            return 200, self.pulls[min(self.gets - 1, len(self.pulls) - 1)]
        if method == "GET" and "/git/ref/heads/" in path:
            return 200, {"object": {"sha": TIP}}
        if method == "GET" and "/commits/" in path:
            first = TIP if path.endswith(CURRENT_MERGE) else "f" * 40
            return 200, {"parents": [{"sha": first}, {"sha": SHA}]}
        if method == "POST" and path.endswith("/cancel"):
            self.posts.append(path)
            return 202, {}
        raise AssertionError(f"unexpected {method} {path}")

    def runs_for_sha(self, sha: str) -> List[Dict[str, Any]]:
        return self.runs

    def set_status(self, sha: str, state: str, context: str, description: str, target_url: str) -> int:
        self.statuses.append((sha, state, context, description))
        return 201


def _pull(mergeable: Optional[bool], state: str, merge: str = CURRENT_MERGE) -> Dict[str, Any]:
    return {
        "base": {"ref": "main"},
        "head": {"sha": SHA, "repo": {"full_name": REPO}},
        "mergeable": mergeable,
        "mergeable_state": state,
        "merge_commit_sha": merge,
    }


class _UnsettledApi(FakeApi):
    """Three PRs that never settle, whichever number is asked for."""

    def __init__(self) -> None:
        super().__init__([_pull(None, "unknown")])


def _check(api: FakeApi, sleep: Any = lambda _s: None) -> Optional[Any]:
    return gate.settle_pulls(api, [7], OWN_RUN, "", sleep=sleep)[0].get(7)


def test_conflicting_cancels_runs_and_fails_status_excluding_own_run() -> None:
    runs = [
        {"id": 1, "status": "in_progress"},
        {"id": 2, "status": "queued"},
        {"id": 3, "status": "completed"},
        {"id": OWN_RUN, "status": "in_progress"},
    ]
    api = FakeApi([_pull(False, "dirty")], runs)
    verdict = _check(api)
    assert verdict.kind == core.CONFLICTING
    assert api.posts == [f"/repos/{REPO}/actions/runs/1/cancel", f"/repos/{REPO}/actions/runs/2/cancel"]
    assert api.statuses == [(SHA, "failure", "no-merge-conflicts", "merge conflict with main: merge main and push")]


def test_mergeable_is_success_and_cancels_nothing() -> None:
    api = FakeApi([_pull(True, "clean")], [{"id": 1, "status": "in_progress"}])
    verdict = _check(api)
    assert verdict.kind == core.MERGEABLE
    assert api.posts == []
    assert api.statuses[0][1] == "success"


def test_unknown_after_retries_is_pending_never_success() -> None:
    api = FakeApi([_pull(None, "unknown")], [{"id": 1, "status": "in_progress"}])
    sleeps: List[float] = []
    verdict = _check(api, sleeps.append)
    assert verdict.kind == core.UNKNOWN
    assert api.gets == gate.UNKNOWN_MAX_ATTEMPTS
    assert len(sleeps) == gate.UNKNOWN_MAX_ATTEMPTS - 1
    assert max(sleeps) <= gate.UNKNOWN_BACKOFF_CAP_SECONDS
    assert api.posts == []
    assert api.statuses[0][1] == "pending"
    assert "unknown" in api.statuses[0][3]


def test_unknown_then_resolved_stops_retrying() -> None:
    api = FakeApi([_pull(None, "unknown"), _pull(False, "dirty")])
    verdict = _check(api)
    assert verdict.kind == core.CONFLICTING
    assert api.gets == 2


def test_true_off_an_older_test_merge_is_never_green() -> None:
    api = FakeApi([_pull(True, "blocked", OLD_MERGE)])
    verdict = _check(api)
    assert verdict.kind == core.UNKNOWN
    assert api.gets == gate.UNKNOWN_MAX_ATTEMPTS
    assert [s[1] for s in api.statuses] == ["pending"]


def test_the_stale_true_that_turned_green_now_fails_once_github_catches_up() -> None:
    api = FakeApi([_pull(True, "blocked", OLD_MERGE), _pull(False, "dirty")], [{"id": 1, "status": "queued"}])
    verdict = _check(api)
    assert verdict.kind == core.CONFLICTING
    assert [s[1] for s in api.statuses] == ["failure"]
    assert api.posts == [f"/repos/{REPO}/actions/runs/1/cancel"]


def test_true_with_no_test_merge_to_show_is_not_green() -> None:
    api = FakeApi([_pull(True, "clean", "")])
    assert _check(api).kind == core.UNKNOWN


def test_is_current_needs_both_parents_in_order() -> None:
    assert core.is_current([TIP, SHA], TIP, SHA)
    assert not core.is_current(["f" * 40, SHA], TIP, SHA)
    assert not core.is_current([TIP, "f" * 40], TIP, SHA)
    assert not core.is_current([SHA, TIP], TIP, SHA)
    assert not core.is_current([], TIP, SHA)


def test_one_wait_covers_every_unsettled_pr() -> None:
    sleeps: List[float] = []
    verdicts, failures = gate.settle_pulls(_UnsettledApi(), [1, 2, 3], OWN_RUN, "", sleep=sleeps.append)
    assert failures == 0 and len(verdicts) == 3
    assert len(sleeps) == gate.UNKNOWN_MAX_ATTEMPTS - 1


def test_classify_malformed_body_is_unknown() -> None:
    assert core.classify({}) == core.UNKNOWN
    assert core.classify({"mergeable": None, "mergeable_state": "clean"}) == core.UNKNOWN
    assert core.classify({"mergeable": True, "mergeable_state": "dirty"}) == core.CONFLICTING


def test_runs_to_cancel_skips_own_and_finished() -> None:
    runs = [{"id": 1, "status": "queued"}, {"id": 2, "status": "completed"}, {"id": 9, "status": "queued"}]
    assert core.runs_to_cancel(runs, 9) == [1]
    assert core.runs_to_cancel(runs, None) == [1, 9]


def test_fork_prs_are_not_checkable() -> None:
    assert core.is_checkable({"head": {"repo": {"full_name": REPO}}}, REPO)
    assert not core.is_checkable({"head": {"repo": {"full_name": "x/y"}}}, REPO)
    assert not core.is_checkable({"head": {"repo": None}}, REPO)


def test_workflow_triggers_permissions_and_no_pat() -> None:
    path = repo_root() / ".github/workflows/pr-merge-conflict-gate.yml"
    text = path.read_text(encoding="utf-8")
    spec = yaml.safe_load(text)
    triggers = spec.get("on", spec.get(True))
    assert triggers["push"]["branches"] == ["main"]
    assert triggers["schedule"] == [{"cron": "*/10 * * * *"}]
    assert "workflow_dispatch" in triggers
    assert set(triggers) == {
        "push",
        "schedule",
        "workflow_dispatch",
    }, "no pull_request trigger since #20825: the sweeps cover every open PR"
    assert "if" not in spec["jobs"]["gate"], "no event filter is left to skip the gate"
    assert spec["jobs"]["gate"]["permissions"] == {
        "contents": "read",
        "statuses": "write",
        "actions": "write",
        "pull-requests": "read",
    }
    assert "AUTOBOT_PUSH_TOKEN" not in text and "AUTOBOT_PROJECT_TOKEN" not in text


class _SweepApi(FakeApi):
    """Two PRs; listing runs raises for the first, cancel fails for the second."""

    def __init__(self, fail_runs: bool, fail_cancel: bool) -> None:
        super().__init__([])
        self.fail_runs, self.fail_cancel = fail_runs, fail_cancel

    def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
        if method == "GET" and "state=open" in path:
            repo = {"full_name": REPO}
            return 200, [{"number": 1, "head": {"repo": repo}}, {"number": 2, "head": {"repo": repo}}]
        if method == "GET" and "/pulls/" in path:
            number = int(path.rsplit("/", 1)[1])
            return 200, {
                "head": {"sha": f"{number}" * 40, "repo": {"full_name": REPO}},
                "mergeable": False,
                "mergeable_state": "dirty",
            }
        if method == "POST" and path.endswith("/cancel"):
            return (500, {}) if self.fail_cancel else (202, {})
        raise AssertionError(f"unexpected {method} {path}")

    def runs_for_sha(self, sha: str) -> List[Dict[str, Any]]:
        if self.fail_runs and sha.startswith("1"):
            raise gate.WatchdogError("boom")
        return [{"id": 1, "status": "queued"}]


def test_one_prs_api_error_does_not_stop_the_next_pr_and_exits_nonzero() -> None:
    api = _SweepApi(fail_runs=True, fail_cancel=False)
    code = gate.run(api, "schedule", "", "main", OWN_RUN, "")
    assert code == 1
    assert [s[0][0] for s in api.statuses] == ["1", "2"]
    assert all(s[1] == "failure" for s in api.statuses)


def test_status_is_set_even_when_cancel_fails() -> None:
    api = _SweepApi(fail_runs=False, fail_cancel=True)
    assert gate.run(api, "push", "", "main", OWN_RUN, "") == 0
    assert len(api.statuses) == 2


def test_fork_pr_on_the_pull_request_path_gets_no_status() -> None:
    pull = _pull(False, "dirty")
    pull["head"]["repo"] = {"full_name": "fork/repo"}
    api = FakeApi([pull], [{"id": 1, "status": "queued"}])
    assert _check(api) is None
    assert api.statuses == [] and api.posts == []


def test_scheduled_sweeps_are_not_cancelled_by_the_next_tick() -> None:
    spec = yaml.safe_load((repo_root() / ".github/workflows/pr-merge-conflict-gate.yml").read_text(encoding="utf-8"))
    assert spec["concurrency"]["cancel-in-progress"] == "${{ github.event_name != 'schedule' }}"


class _FlakyClient(gate.GitHubApi):
    """The real client over a scripted wire: the commit read answers ``bad`` times with ``status`` first."""

    def __init__(self, status: int, bad: int) -> None:
        super().__init__("t", REPO)
        self.fake, self.status, self.bad, self.slept = FakeApi([_pull(True, "clean")]), status, bad, []

    def _send(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any, Any]:
        if "/commits/" in path and self.bad:
            self.bad -= 1
            return self.status, {"message": "Server Error"}, None
        return (*self.fake.request(method, path, payload), None)

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def set_status(self, sha: str, state: str, context: str, description: str, target_url: str) -> int:
        self.fake.statuses.append((sha, state, context, description))
        return 201


def test_22803_a_502_then_200_test_merge_read_succeeds_through_the_client() -> None:
    api = _FlakyClient(502, 1)
    verdict = gate.settle_pulls(api, [7], OWN_RUN, "", sleep=lambda _s: None)[0][7]
    assert verdict.state == "success" and api.slept == [gate_api.TRANSIENT_BACKOFF_SECONDS]


def test_22803_a_read_still_502_after_the_client_budget_is_re_read_next_pass_not_fatal() -> None:
    api = _FlakyClient(502, gate_api.TRANSIENT_RETRIES + 1)
    verdicts, failures = gate.settle_pulls(api, [7], OWN_RUN, "", sleep=lambda _s: None)
    assert failures == 0 and verdicts[7].state == "success"


def test_22803_a_read_that_never_recovers_is_a_failure_only_after_every_pass() -> None:
    api = _FlakyClient(502, 10**6)
    waits: List[float] = []
    verdicts, failures = gate.settle_pulls(api, [7], OWN_RUN, "", sleep=waits.append)
    assert (verdicts, failures) == ({}, 1) and len(waits) == gate.UNKNOWN_MAX_ATTEMPTS - 1
    assert api.fake.statuses == []


# 403, not 404/422: those two answer "GitHub has no test merge to show" and read as UNKNOWN, by design.
def test_22803_a_lasting_read_error_is_not_re_read() -> None:
    api = _FlakyClient(403, 10**6)
    waits: List[float] = []
    assert gate.settle_pulls(api, [7], OWN_RUN, "", sleep=waits.append)[1] == 1 and waits == []


def test_22803_unknown_after_every_pass_is_pending_and_the_run_still_exits_zero() -> None:
    api = FakeApi([_pull(None, "unknown")])
    verdicts, failures = gate.settle_pulls(api, [7], OWN_RUN, "", sleep=lambda _s: None)
    assert failures == 0 and verdicts[7].state == "pending"
    assert [s[1] for s in api.statuses] == ["pending"]


class _SlowApi(_UnsettledApi):
    """Unsettled PRs whose every request costs ``cost`` seconds of a fake clock."""

    def __init__(self, cost: float) -> None:
        super().__init__()
        self.now, self.cost = 0.0, cost

    def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
        self.now += self.cost
        return super().request(method, path, payload)


def test_20573_the_settling_loop_stops_re_reading_while_one_more_pass_still_fits_the_deadline() -> None:
    api = _SlowApi(cost=20.0)
    numbers = [1, 2, 3, 4, 5]
    deadline = 360.0
    verdicts, failures = gate.settle_pulls(
        api,
        numbers,
        OWN_RUN,
        "",
        sleep=lambda s: setattr(api, "now", api.now + s),
        clock=lambda: api.now,
        deadline=deadline,
    )
    # The forced final pass publishes before the deadline: reads plus sleeps never pass it.
    assert api.now <= deadline
    assert api.gets < gate.UNKNOWN_MAX_ATTEMPTS * len(numbers)
    # The sweep still reports: every PR got its one pending status and none counts as failed.
    assert failures == 0 and sorted(verdicts) == numbers
    assert [s[1] for s in api.statuses] == ["pending"] * len(numbers)


def test_20573_a_lasting_read_error_is_still_failed_when_the_budget_forces_the_final_pass() -> None:
    api = _FlakyClient(502, 10**6)
    now = [0.0]
    sleeps: List[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += 100.0  # the one backoff spends the whole budget

    verdicts, failures = gate.settle_pulls(api, [7], OWN_RUN, "", sleep=sleep, clock=lambda: now[0], deadline=100.0)
    # Pass 1 starts inside the budget (not final, 502 is re-read); pass 2 is forced final and fails.
    assert len(sleeps) == 1 and (verdicts, failures) == ({}, 1)


class _Logged:
    """Records the gate logger's error and warning lines."""

    def __init__(self) -> None:
        self.errors: List[str] = []
        self.warnings: List[str] = []

    def error(self, message: str, *args: Any) -> None:
        self.errors.append(message % args)

    def warning(self, message: str, *args: Any) -> None:
        self.warnings.append(message % args)

    def __getattr__(self, _name: str) -> Any:
        return lambda *_a, **_k: None


class _TimedClient(gate.GitHubApi):
    """The real client's deadline over a scripted wire; every attempt costs ``cost`` s of a fake clock."""

    def __init__(self, count: int, cost: float) -> None:
        self.now = 0.0
        super().__init__("t", REPO, clock=lambda: self.now)
        self.count, self.cost, self.sent = count, cost, []

    def _send(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any, Any]:
        self._within_deadline(self.timeout)  # the client's own pre-attempt check, then the wire
        self.sent.append((self.now, method, path))
        self.now += self.cost
        repo = {"full_name": REPO}
        if "state=open" in path:
            return 200, [{"number": n, "head": {"repo": repo}} for n in range(1, self.count + 1)], None
        if method == "POST":
            return (201 if "/statuses/" in path else 202), {}, None
        if "/actions/runs?" in path:
            return 200, {"workflow_runs": [{"id": 1, "status": "queued"}]}, None
        number = int(path.rsplit("/", 1)[1])
        head = {"sha": str(number) * 40, "repo": repo}
        return 200, {"head": head, "mergeable": False, "mergeable_state": "dirty"}, None

    def posted(self, kind: str) -> List[str]:
        return [path for _, method, path in self.sent if method == "POST" and kind in path]


def test_22904_posts_that_push_past_the_run_deadline_stop_the_run_and_leave_the_unread_pending(
    monkeypatch: Any,
) -> None:
    logged = _Logged()
    monkeypatch.setattr(gate, "logger", logged)
    monkeypatch.setattr(gate, "RUN_BUDGET_SECONDS", 100.0)
    api = _TimedClient(count=8, cost=10.0)  # listing 10 s, then 4 requests (GET, status, runs, cancel) per PR
    assert gate.run(api, "push", "", "main", None, "") == 0  # a budget miss is pending, not red (#22904)
    # PRs 1-2 finish at t=90; PR 3's read ends at t=100 and its status POST is refused: no request after it.
    assert len(api.posted("/statuses/")) == 2 and len(api.posted("/cancel")) == 2
    assert all(started < 100.0 for started, _, _ in api.sent) and api.now == 100.0
    assert logged.errors == []
    assert logged.warnings == [
        "run budget exhausted; not read, no new status: " + ", ".join(f"#{n}" for n in range(3, 9))
    ]
    assert {p.split("/statuses/")[1] for p in api.posted("/statuses/")} == {"1" * 40, "2" * 40}  # no green for the rest


def _scripted_check(monkeypatch: Any, steps: Dict[int, Any]) -> None:
    """``check_pull`` replaced by one outcome per PR: an exception to raise, or a verdict to return."""

    def fake(api: Any, number: int, own: Any, url: str, tips: Any, final: bool, published: Any = None) -> Any:
        step = steps[number]
        if isinstance(step, Exception):
            raise step
        return step

    monkeypatch.setattr(gate, "check_pull", fake)


_BAD_GATEWAY = "cannot read PR #1 (HTTP 502): {'message': 'Bad Gateway'}"


class _PassApi(FakeApi):
    """One scripted PR read per pass (502, unknown, dirty, deadline); the run listing may hit the deadline."""

    def __init__(self, script: Dict[int, List[str]], deadline_on_runs: Tuple[int, ...] = ()) -> None:
        super().__init__([])
        self.script, self.deadline_on_runs = {n: list(steps) for n, steps in script.items()}, deadline_on_runs

    def request(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any]:
        if method != "GET" or "/pulls/" not in path:
            return super().request(method, path, payload)
        number = int(path.rsplit("/", 1)[1])
        step = self.script[number].pop(0)
        if step == "deadline":
            raise gate_api.DeadlineExceeded("late")
        if step == "502":
            return 502, {"message": "Bad Gateway"}
        pull = _pull(None, "unknown") if step == "unknown" else _pull(False, "dirty")
        return 200, {**pull, "head": {"sha": str(number) * 40, "repo": {"full_name": REPO}}}

    def runs_for_sha(self, sha: str) -> List[Dict[str, Any]]:
        if int(sha[0]) in self.deadline_on_runs:
            raise gate_api.DeadlineExceeded("late")
        return self.runs


def _settle(api: _PassApi, numbers: List[int], monkeypatch: Any) -> Tuple[Dict[int, Any], int, _Logged]:
    logged = _Logged()
    monkeypatch.setattr(gate, "logger", logged)
    verdicts, failures = gate.settle_pulls(api, numbers, OWN_RUN, "", sleep=lambda _s: None)
    return verdicts, failures, logged


def test_22904_a_deferred_read_error_is_still_a_failure_when_the_deadline_then_hits(monkeypatch: Any) -> None:
    logged = _Logged()
    monkeypatch.setattr(gate, "logger", logged)
    _scripted_check(monkeypatch, {1: gate.ReadError("502", 502), 2: gate_api.DeadlineExceeded("late"), 3: None})
    waiting, failures = gate._read_pass(None, [1, 2, 3], OWN_RUN, "", False, {}, set())
    assert (waiting, failures) == ([], 1)  # the 502 on #1 is not dropped; #2 and #3 are only unread
    assert logged.errors == ["run budget exhausted, unresolved read errors: #1"]
    # the 502 deferral is logged once; #1 is an unresolved error (above), never also "not read"
    assert logged.warnings == [
        "PR #1: 502; re-reading next pass",
        "run budget exhausted; not read, no new status: #2, #3",
    ]


def test_22904_across_passes_a_pr_errored_then_hit_by_the_deadline_is_one_failure(monkeypatch: Any) -> None:
    api = _PassApi({1: ["502", "deadline"]})
    verdicts, failures, logged = _settle(api, [1], monkeypatch)
    assert (verdicts, failures) == ({}, 1)
    assert logged.errors == ["run budget exhausted, unresolved read errors: #1"]


def test_22904_across_passes_a_read_error_cleared_by_a_verdict_does_not_fail_a_later_deadline(
    monkeypatch: Any,
) -> None:
    api = _PassApi({1: ["502", "dirty"], 2: ["unknown", "deadline"]})
    verdicts, failures, logged = _settle(api, [1, 2], monkeypatch)
    assert failures == 0 and logged.errors == [] and verdicts[1].state == "failure"
    assert logged.warnings == [
        f"PR #1: {_BAD_GATEWAY}; re-reading next pass",
        "run budget exhausted; not read, no new status: #2",
    ]


def test_22904_across_passes_a_pr_errored_then_published_before_the_deadline_is_not_a_failure(
    monkeypatch: Any,
) -> None:
    api = _PassApi({1: ["502", "dirty"]}, deadline_on_runs=(1,))  # status lands, then the run listing hits the deadline
    verdicts, failures, logged = _settle(api, [1], monkeypatch)
    assert failures == 0 and logged.errors == [] and [s[1] for s in api.statuses] == ["failure"]
    assert logged.warnings == [
        f"PR #1: {_BAD_GATEWAY}; re-reading next pass",
        "run budget exhausted after PR #1's status was published; its run cancel is incomplete",
    ]


def test_22904_a_pr_whose_status_was_published_is_not_reported_as_unread(monkeypatch: Any) -> None:
    logged = _Logged()
    monkeypatch.setattr(gate, "logger", logged)
    api = _PassApi({1: ["dirty"], 2: ["dirty"]}, deadline_on_runs=(1,))
    assert gate._read_pass(api, [1, 2], OWN_RUN, "", False, {}, set()) == ([], 0)
    assert api.statuses[0][1] == "failure" and len(api.statuses) == 1  # the real check_pull set the status first
    assert logged.warnings == [
        "run budget exhausted after PR #1's status was published; its run cancel is incomplete",
        "run budget exhausted; not read, no new status: #2",
    ]


def test_22904_the_sweep_order_rotates_with_the_run_id_and_keeps_every_pr() -> None:
    assert gate.rotate([1, 2, 3, 4], None) == [1, 2, 3, 4] and gate.rotate([], 7) == []
    assert gate.rotate([1, 2, 3, 4], 6) == [3, 4, 1, 2]
    assert sorted(gate.rotate(list(range(1, 6)), 12345)) == [1, 2, 3, 4, 5]


def test_20573_the_pr_listing_hitting_the_deadline_is_a_red_run_with_a_clear_message(monkeypatch: Any) -> None:
    logged = _Logged()
    monkeypatch.setattr(gate, "logger", logged)
    monkeypatch.setattr(gate, "RUN_BUDGET_SECONDS", 100.0)
    api = _TimedClient(count=gate.PAGE_SIZE, cost=100.0)  # a full first page, so a second page is asked for
    assert gate.run(api, "schedule", "", "main", OWN_RUN, "") == 1
    assert len(api.sent) == 1 and api.posted("/statuses/") == []
    assert len(logged.errors) == 1 and "before the open PR list was read, no PR checked" in logged.errors[0]


def test_20573_the_run_budget_is_the_clients_deadline_and_a_client_without_one_is_unbounded() -> None:
    api = _TimedClient(count=1, cost=1.0)
    assert api.deadline is None and api._within_deadline(30) == 30
    assert 60.0 <= gate.RUN_BUDGET_SECONDS <= 780.0  # the clamp keeps setup + budget inside the 900 s job timeout
