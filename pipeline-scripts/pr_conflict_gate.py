# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fail a conflicting PR's CI at once (#19769): cancel its runs, set ``no-merge-conflicts``.

Event ``pull_request``: checks the one PR (``PR_NUMBER``). Event ``push`` to main:
checks every open PR into main, ``train-*`` branches included. Decisions are in
``pr_conflict_gate_core.py``; this file is the GitHub REST layer.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pr_conflict_gate_core as core  # noqa: E402
from github_api import TRANSIENT_STATUSES, DeadlineExceeded, GitHubApi, WatchdogError, build_api  # noqa: E402

from autobot_shared.env_utils import env_float_clamped, env_int_clamped  # noqa: E402
from autobot_shared.logging_manager import get_logger  # noqa: E402

logger = get_logger(__name__)

#: Bounded backoff while GitHub reports mergeable=null or a test merge older than the base tip.
#: The default waits 255s in all, across the whole sweep.
UNKNOWN_MAX_ATTEMPTS = env_int_clamped("PR_CONFLICT_GATE_MAX_ATTEMPTS", 8, 1, 10)
#: The one wall-clock budget of a run, from before the PR listing to the last status (#20573). It is
#: the GitHub client's ``deadline``: past it no request starts, every request timeout and backoff wait
#: is capped at the time left, so nothing outlives it. The job's ``timeout-minutes`` is 15 (900 s):
#: worst case = job setup (checkout, python) + 720 s + 0 in-flight remainder, leaving ~180 s of setup
#: headroom; the clamp's 780 s ceiling still leaves 120 s. The settling loop forces its final pass
#: (the one that publishes UNKNOWN as pending) while a whole pass still fits before this deadline.
#: A sweep that runs out of budget is a warning, not a failure (#22904): unread PRs get no status.
RUN_BUDGET_SECONDS = env_float_clamped("PR_CONFLICT_GATE_RUN_BUDGET_SECONDS", 720.0, 60.0, 780.0)
UNKNOWN_BACKOFF_SECONDS = env_float_clamped("PR_CONFLICT_GATE_BACKOFF_SECONDS", 5.0, 0.0, 60.0)
UNKNOWN_BACKOFF_FACTOR = 2.0
UNKNOWN_BACKOFF_CAP_SECONDS = 60.0
PAGE_SIZE = 100
MAX_PAGES = 20


class GateError(RuntimeError):
    """A REST call failed in a way that means the gate could not do its job."""


class ReadError(GateError):
    """A read of GitHub state failed; ``status`` tells a transient answer from a lasting one (#22803)."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def _get_pull(api: GitHubApi, number: int) -> Dict[str, Any]:
    status, body = api.request("GET", f"/repos/{api.repository}/pulls/{number}")
    if status != 200 or not isinstance(body, dict):
        raise ReadError(f"cannot read PR #{number} (HTTP {status}): {body}", status)
    return body


def _test_merge_parents(api: GitHubApi, pull: Dict[str, Any]) -> List[str]:
    """Parents of GitHub's test merge; empty when it has none to show."""
    sha = pull.get("merge_commit_sha")
    if not sha:
        return []
    status, body = api.request("GET", f"/repos/{api.repository}/commits/{sha}")
    if status in (404, 422):
        return []
    if status != 200 or not isinstance(body, dict):
        raise ReadError(f"cannot read test merge {sha[:12]} (HTTP {status}): {body}", status)
    return [parent["sha"] for parent in body.get("parents", [])]


def _base_tip(api: GitHubApi, branch: str, tips: Dict[str, str]) -> str:
    """The branch's live tip, read once a pass: a PR's ``base.sha`` lags it (#20573)."""
    if branch not in tips:
        status, body = api.request("GET", f"/repos/{api.repository}/git/ref/heads/{branch}")
        if status != 200 or not isinstance(body, dict):
            raise ReadError(f"cannot read {branch} (HTTP {status}): {body}", status)
        tips[branch] = body["object"]["sha"]
    return tips[branch]


def read_pull(api: GitHubApi, number: int, tips: Dict[str, str]) -> tuple[str, Dict[str, Any]]:
    """Classify one PR; a ``mergeable: true`` read off an older test merge is UNKNOWN (#20573)."""
    pull = _get_pull(api, number)
    kind = core.classify(pull)
    if kind == core.MERGEABLE:
        tip = _base_tip(api, pull["base"]["ref"], tips)
        if not core.is_current(_test_merge_parents(api, pull), tip, pull["head"]["sha"]):
            kind = core.UNKNOWN
    return kind, pull


def cancel_runs(api: GitHubApi, sha: str, own_run_id: Optional[int]) -> List[int]:
    """Cancel the head's queued/in-progress runs except this workflow's own."""
    cancelled: List[int] = []
    for run_id in core.runs_to_cancel(api.runs_for_sha(sha), own_run_id):
        status, body = api.request("POST", f"/repos/{api.repository}/actions/runs/{run_id}/cancel")
        if status in (202, 409):  # 409: already finished or cancelling
            cancelled.append(run_id)
        else:
            logger.warning("cannot cancel run %s on %s (HTTP %s): %s", run_id, sha[:12], status, body)
    return cancelled


def check_pull(
    api: GitHubApi,
    number: int,
    own_run_id: Optional[int],
    target_url: str,
    tips: Dict[str, str],
    final: bool,
    published: Optional[Set[int]] = None,
) -> Optional[core.Verdict]:
    """One read of one PR. UNKNOWN publishes only on the final pass, so a settling PR keeps its status.

    ``published`` collects the PR numbers whose status landed, so a deadline during the run
    listing/cancelling that follows is not reported as an unread PR (#22904).
    """
    kind, pull = read_pull(api, number, tips)
    # A fork head is outside this repository: the status API cannot reach it and a fork
    # token is read-only. No status at all; whether a fork PR needs the required context
    # is a branch-protection decision for the maintainer (#19769).
    if not core.is_checkable(pull, api.repository):
        logger.info("PR #%s is from a fork; the status API cannot reach its head, skipped", number)
        return None
    sha = pull["head"]["sha"]
    verdict = core.decide(kind)
    if kind == core.UNKNOWN and not final:
        return verdict
    # The status first: it must land even when listing or cancelling runs fails.
    status = api.set_status(sha, verdict.state, core.STATUS_CONTEXT, verdict.description, target_url)
    if status != 201:
        raise GateError(f"cannot set {core.STATUS_CONTEXT} on PR #{number} (HTTP {status})")
    if published is not None:
        published.add(number)
    cancelled = cancel_runs(api, sha, own_run_id) if verdict.cancel_runs else []
    logger.info("PR #%s %s: status %s, cancelled %s", number, kind, verdict.state, cancelled)
    return verdict


def _read_once(
    api: GitHubApi,
    number: int,
    own_run_id: Optional[int],
    target_url: str,
    tips: Dict[str, str],
    final: bool,
    published: Optional[Set[int]] = None,
) -> tuple[Optional[core.Verdict], bool, bool]:
    """``(verdict, unsettled, failed)`` for one PR on one pass; raises only ``DeadlineExceeded``."""
    try:
        verdict = check_pull(api, number, own_run_id, target_url, tips, final, published)
    except DeadlineExceeded:
        raise
    except ReadError as exc:
        # The client already retried; a read still failing transiently is re-read on the next pass
        # of the settling loop, and is a failure only once the passes are spent (#22803).
        if exc.status in TRANSIENT_STATUSES and not final:
            logger.warning("PR #%s: %s; re-reading next pass", number, exc)
            return None, True, False
        logger.error("PR #%s: %s", number, exc)
        return None, False, True
    except (GateError, WatchdogError) as exc:
        logger.error("PR #%s: %s", number, exc)
        return None, False, True
    return verdict, verdict is not None and verdict.kind == core.UNKNOWN and not final, False


def settle_pulls(
    api: GitHubApi,
    numbers: Sequence[int],
    own_run_id: Optional[int],
    target_url: str,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    deadline: float = float("inf"),
) -> tuple[Dict[int, core.Verdict], int]:
    """Read every PR, then re-read the unsettled until ``deadline`` (#20573).

    The final pass (last attempt, or no time left for one more pass) publishes UNKNOWN as pending.
    """
    verdicts: Dict[int, core.Verdict] = {}
    failures, waiting, delay, pass_seconds = 0, list(numbers), UNKNOWN_BACKOFF_SECONDS, 0.0
    errored: Set[int] = set()  # PRs whose last read ended in a deferred read error, not yet re-read OK
    for attempt in range(UNKNOWN_MAX_ATTEMPTS):
        if attempt:
            sleep(max(0.0, min(delay, deadline - clock())))
            delay = min(delay * UNKNOWN_BACKOFF_FACTOR, UNKNOWN_BACKOFF_CAP_SECONDS)
        started = clock()
        final = attempt == UNKNOWN_MAX_ATTEMPTS - 1 or started + 2 * pass_seconds >= deadline
        waiting, failed = _read_pass(api, waiting, own_run_id, target_url, final, verdicts, errored)
        failures += failed
        pass_seconds = clock() - started
        logger.info("pass %s final=%s: %s unsettled, %.0fs", attempt + 1, final, len(waiting), pass_seconds)
        if not waiting:
            break
    return verdicts, failures


def _read_pass(
    api: GitHubApi,
    waiting: Sequence[int],
    own_run_id: Optional[int],
    target_url: str,
    final: bool,
    verdicts: Dict[int, core.Verdict],
    errored: Set[int],
) -> tuple[List[int], int]:
    """One pass over ``waiting``; records verdicts, returns the still-unsettled and the failure count.

    When the client's deadline passes it reads no more and nothing is left to re-read (#22904).
    The unread and unsettled PRs get no new status (their existing status stands), which is a
    warning, not a failure. A PR whose status was published before the deadline is reported as
    incomplete cancellation, and a read error still deferred (``errored``) is a failure: the
    budget must not turn a real read error into exit 0.
    """
    tips: Dict[str, str] = {}
    unsettled: List[int] = []
    published: Set[int] = set()
    failures = 0
    for index, number in enumerate(waiting):
        try:
            verdict, retry, failed = _read_once(api, number, own_run_id, target_url, tips, final, published)
        except DeadlineExceeded:
            return [], failures + _budget_miss([*waiting[index:], *unsettled], published, errored)
        failures += failed
        if verdict is not None:
            verdicts[number] = verdict
        if retry and verdict is None:
            errored.add(number)
        else:
            errored.discard(number)
        if retry:
            unsettled.append(number)
    return unsettled, failures


def _budget_miss(lost: Sequence[int], published: Set[int], errored: Set[int]) -> int:
    """Log a run-budget miss; returns the count of unresolved read errors, which stay failures."""
    for number in (n for n in lost if n in published):
        logger.warning("run budget exhausted after PR #%s's status was published; its run cancel is incomplete", number)
    unread = [n for n in lost if n not in published]
    if unread:
        logger.warning("run budget exhausted; not read, no new status: %s", ", ".join(f"#{n}" for n in unread))
    if errored:
        logger.error("run budget exhausted, unresolved read errors: %s", ", ".join(f"#{n}" for n in sorted(errored)))
    return len(errored)


def open_pull_numbers(api: GitHubApi, base: str) -> List[int]:
    numbers: List[int] = []
    for page in range(1, MAX_PAGES + 1):
        path = f"/repos/{api.repository}/pulls?state=open&base={base}&per_page={PAGE_SIZE}&page={page}"
        status, body = api.request("GET", path)
        if status != 200 or not isinstance(body, list):
            raise GateError(f"cannot list open PRs (HTTP {status}): {body}")
        numbers += [p["number"] for p in body if core.is_checkable(p, api.repository)]
        if len(body) < PAGE_SIZE:
            return numbers
    raise GateError("more open PRs than the page bound")


def rotate(numbers: List[int], run_id: Optional[int]) -> List[int]:
    """Start the sweep at a run-dependent offset so a budget miss never starves the same tail (#22904)."""
    if not numbers or run_id is None:
        return numbers
    offset = run_id % len(numbers)
    return numbers[offset:] + numbers[:offset]


def run(
    api: GitHubApi,
    event: str,
    pr_number: str,
    base: str,
    own_run_id: Optional[int],
    target_url: str,
) -> int:
    """The one run: the budget starts here, before the PR listing, and bounds every request (#20573).

    The client's own ``api.clock`` is the single time source for the deadline and the settling loop.
    """
    deadline = api.clock() + RUN_BUDGET_SECONDS
    api.deadline = deadline
    try:
        numbers = [int(pr_number)] if event == "pull_request" else open_pull_numbers(api, base)
    except DeadlineExceeded as exc:
        logger.error("run budget exhausted before the open PR list was read, no PR checked: %s", exc)
        return 1
    numbers = rotate(numbers, own_run_id)
    verdicts, failures = settle_pulls(api, numbers, own_run_id, target_url, clock=api.clock, deadline=deadline)
    unknown = sum(verdict.kind == core.UNKNOWN for verdict in verdicts.values())
    if unknown:
        logger.warning("%s PR(s) still UNKNOWN after %s attempts", unknown, UNKNOWN_MAX_ATTEMPTS)
    return 1 if failures else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        api = build_api()
    except WatchdogError as exc:
        logger.error("cannot build the GitHub client: %s", exc)
        return 1
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    target_url = f"{server}/{api.repository}/actions/runs/{run_id}" if run_id else ""
    return run(
        api,
        os.environ.get("GITHUB_EVENT_NAME", ""),
        os.environ.get("PR_NUMBER", ""),
        os.environ.get("BASE_BRANCH", "main"),
        int(run_id) if run_id.isdigit() else None,
        target_url,
    )


if __name__ == "__main__":
    sys.exit(main())
