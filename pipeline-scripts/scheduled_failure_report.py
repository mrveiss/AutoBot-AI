#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sweep: one issue per failing non-PR workflow, closed when it passes again (#21592, #22730).

Run by `.github/workflows/scheduled-failure-report.yml`. Nothing is listed by hand:

1. **Which workflows.** Every ``.github/workflows/*.yml|*.yaml`` that declares a non-PR event (#22730): ``schedule``
   (with a cron), ``push`` (judged on ``main``, ``release`` and, when it lists ``tags``, tag
   pushes), ``workflow_dispatch`` (on ``main``), ``issues``, ``issue_comment``, ``release``, ``workflow_run``
   and any other. ``pull_request``, ``pull_request_target``, ``merge_group`` and
   ``workflow_call`` are judged elsewhere and never watched. PyYAML (YAML 1.1) parses the bare key ``on`` as
   ``True``, so both spellings are read, in string, list and map forms.
   A bare ``schedule`` without a cron never fires and does not count.
2. **The verdict.** One ``GET .../runs?event=..&status=completed&per_page=RUNS_PER_QUERY`` per (workflow, event
   [, branch]) query, so a workflow costs one call per watched event, never one per run. The newest COMPLETED run of
   each stream (an event; pushes split by branch, all tags one stream) decides: ``success`` passes; ``failure``,
   ``timed_out`` and ``startup_failure`` fail. ``cancelled``, ``skipped``, ``neutral``, ``stale`` and
   ``action_required`` say nothing about the workflow, so the next older run decides. The workflow FAILS while any
   stream fails (one passing event cannot hide a failing one) and passes only when no stream fails. No completed run
   at all: ``never-run``, a WARNING for a cron-scheduled workflow only; it becomes ``never-fired`` (handled like a
   failing workflow) once GitHub has known it for more than ``NEVER_RUN_DAYS`` (env
   ``SCHEDULED_FAILURE_NEVER_RUN_DAYS``, default 7). A workflow with no cron that has not run is not an error. The
   age is the ``created_at`` of ``GET /actions/workflows/{file}``; a 404 (not on the default branch yet) is too new.
3. **The issue.** (Markers, matching and text: ``scheduled_failure_issues.py``.) Found by a hidden marker
   on the first body line among the open issues; the title is never matched. Failing and no issue: open one
   with the milestone and labels the issue-structure sweep requires, then attach it to the umbrella issue as
   a native sub-issue (an own issue found without a parent is attached on a later sweep). Failing with an
   issue: a NEW comment per failing run, never twice for the same run. Passing with the sweep's own issue:
   close it, then a closing comment.
4. **A person's issue.** An open issue whose body carries the line
   ``<!-- scheduled-failure-tracks:<workflow file name> -->`` is opted in: the sweep comments THERE instead
   of opening its own (idempotent per run) and never closes it. On recovery it adds one "passes again"
   note, and only when its own last word on that issue was a failure. Naming the file is not opting in.

The failing step of a failed job is ``ci_red_cause.first_failing_step`` (the earliest one), the one home of
that rule. ``--dry-run`` reads everything and writes nothing. Stdlib plus PyYAML; HTTP goes through
``github_api.GitHubApi``, the issue client and paginator are ``issue_api`` (#19522), the comment
reader is the shared helper (#12984). The report goes to STDOUT, diagnostics at WARNING or above.
"""

from __future__ import annotations

import argparse
import sys
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
# CI runs this as a bare ``python3 pipeline-scripts/...``, so the repo root is added the way the
# sibling pipeline scripts do (audit_unwired_trackers.py), then this directory for the shared clients.
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_red_cause import first_failing_step  # noqa: E402
from github_api import WatchdogApiError, WatchdogError, build_api  # noqa: E402
from issue_api import IssueApiError, IssueClient, list_issues  # noqa: E402
from scheduled_failure_issues import (  # noqa: E402
    ISSUE_LABELS,
    MILESTONE_TITLE,
    NOT_DETERMINED,
    PHASE_LABEL,
    SCHEDULE_QUERY,
    Failure,
    Json,
    RunQuery,
    ScheduledWorkflowFile,
    Targets,
    build_targets,
    failure_comment,
    has_parent,
    issue_body,
    issue_title,
    last_word_is_failure,
    marker_events,
    passing_comment,
    reported_keys,
    run_key,
)
from workflow_failure_logic import (  # noqa: E402,F401  (re-exported: the tests and callers reach them here)
    BRANCH_EVENTS,
    DEFAULT_BRANCH,
    FAILING_CONCLUSIONS,
    PASSING_CONCLUSIONS,
    PR_EVENTS,
    REPORT_BRANCHES,
    RUNS_PER_QUERY,
    STATE_FAILING,
    STATE_INCONCLUSIVE,
    STATE_NEVER_FIRED,
    STATE_NEVER_RUN,
    STATE_PASSING,
    TAG_QUERY,
    TAG_RE,
    TAG_STREAM,
    Verdict,
    combined_verdict,
    event_names,
    newest_tag,
    run_queries,
    settle,
    settle_schedule,
    stream_of,
    tag_version_key,
    triggers_declare_schedule,
    triggers_of,
    verdict_of,
)

from autobot_shared.env_utils import env_int_clamped  # noqa: E402
from autobot_shared.logging_manager import get_logger  # noqa: E402

logger = get_logger(__name__)

WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
MAX_ISSUE_PAGES = 50
MAX_TAG_PAGES = 5
# Trackers one sweep may open; the rest wait for the next sweep (the marker finds a tracker, so nothing doubles).
MAX_NEW_ISSUES = env_int_clamped("WORKFLOW_FAILURE_MAX_NEW_ISSUES", 10, min_v=1)
# The sweep needs roughly one call per watched event plus issue pages; below this many left it does not start.
MIN_RATE_REMAINING = env_int_clamped("WORKFLOW_FAILURE_MIN_RATE_REMAINING", 400, min_v=0)
MAX_RATE_ERRORS = env_int_clamped("WORKFLOW_FAILURE_MAX_RATE_ERRORS", 3, min_v=1)
RATE_LIMIT_STATUSES = (403, 429)
ACTION_DEFER = "deferred"
MILESTONE_PAGE_SIZE = 100
JOB_FAILED: FrozenSet[str] = frozenset({"failure", "timed_out"})


ACTION_OPEN = "open"
ACTION_UPDATE = "update"
ACTION_CLOSE = "close"
ACTION_RECOVER = "recovered-note"
ACTION_NONE = "none"
ACTION_ALREADY = "already-reported"
WRITING_ACTIONS = frozenset({ACTION_OPEN, ACTION_UPDATE, ACTION_CLOSE, ACTION_RECOVER})

NO_JOB_STARTED = "none: the run ended before any job started"
NEVER_RUN_NOTE = "WARNING: scheduled, but no scheduled run has completed"


class SweepError(IssueApiError):
    """The API answered with something this sweep cannot act on."""


class RateLimited(SweepError):
    """The API refused for quota (403 or 429); repeated, it ends the sweep instead of burning the rest."""


@dataclass
class OpenBudget:
    left: int = MAX_NEW_ISSUES


# ---- pure: which workflows are scheduled ------------------------------------------------


def workflow_files(directory: Path) -> List[Path]:
    return sorted(path for pattern in ("*.yml", "*.yaml") for path in directory.glob(pattern))


def _workflow_name(doc: Json, path: Path) -> str:
    name = doc.get("name")
    return name.strip() if isinstance(name, str) and name.strip() else path.stem


def scan_workflows(directory: Path = WORKFLOW_DIR) -> Tuple[List[ScheduledWorkflowFile], List[str]]:
    """``(watched workflows, problems)``: every workflow with a non-PR event; an unreadable file is a problem."""
    found: List[ScheduledWorkflowFile] = []
    problems: List[str] = []
    for path in workflow_files(directory):
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            problems.append(f"{path.name}: cannot be read ({type(exc).__name__})")
            continue
        queries = run_queries(triggers_of(doc))
        if queries:
            found.append(ScheduledWorkflowFile(path.name, _workflow_name(doc, path), queries))
    return found, problems


def scheduled_workflows(directory: Path = WORKFLOW_DIR) -> List[ScheduledWorkflowFile]:
    """The watched workflows that declare a cron: the #21592 coverage guard compares exactly these."""
    return [wf for wf in scan_workflows(directory)[0] if wf.scheduled]


# ---- pure: verdict and plan -------------------------------------------------------------


def plan_for(verdict: Verdict, issue: Optional[Json], human: bool = False) -> str:
    """open / update / close / recovered-note / none, from the verdict and the workflow's issue (or None)."""
    if verdict.state in (STATE_FAILING, STATE_NEVER_FIRED):
        return ACTION_UPDATE if issue else ACTION_OPEN
    if verdict.state == STATE_PASSING and issue:
        return ACTION_RECOVER if human else ACTION_CLOSE
    return ACTION_NONE


def first_failed_job(jobs: Iterable[Json]) -> Failure:
    """The first failed job and its earliest failed step; a run with no job at all failed at start-up."""
    listed = list(jobs)
    if not listed:
        return Failure(NO_JOB_STARTED, "-")
    for job in listed:
        if job.get("conclusion") in JOB_FAILED:
            step = first_failing_step(job.get("steps") or [])
            return Failure(job.get("name") or NOT_DETERMINED, step.get("name") if step else NOT_DETERMINED)
    return Failure()


def never_run_note(state: str, age: Optional[int]) -> str:
    """The WARNING column for a workflow with no completed scheduled run; empty for every other state."""
    if state not in (STATE_NEVER_RUN, STATE_NEVER_FIRED):
        return ""
    return NEVER_RUN_NOTE if age is None else f"{NEVER_RUN_NOTE} (registered {age} days ago)"


# ---- IO ---------------------------------------------------------------------------------


class SweepClient(IssueClient):
    """The shared issue client, raising ``SweepError``, plus the Actions, milestone and sub-issue calls."""

    error = SweepError

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.problems: List[str] = []
        self._milestone: Optional[int] = None
        self._milestone_read = False
        self._tag: Optional[str] = None
        self._tag_read = False

    def comments(self, number: int) -> List[Json]:
        """The shared reader opens its own connection; its OSError/ValueError become a SweepError (one workflow)."""
        try:
            return super().comments(number)
        except (OSError, ValueError) as exc:
            raise self.error(f"cannot read the comments of #{number}: {type(exc).__name__}: {exc}") from exc

    def call(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None, ok=(200,)) -> Any:
        """The shared call, but a quota refusal (403/429) is a ``RateLimited`` so the abort streak counts it."""
        status, body = self.api.request(method, path, payload)
        if status not in ok:
            raise self._refusal(f"{method} {path}", status, body)
        return body

    def _refusal(self, what: str, status: int, body: Any) -> SweepError:
        """The error for a refused call: ``RateLimited`` for a quota refusal, else a plain ``SweepError``."""
        kind = RateLimited if status in RATE_LIMIT_STATUSES else self.error
        return kind(f"{what}: HTTP {status}: {body}")

    def query_runs(self, file: str, query: RunQuery = SCHEDULE_QUERY) -> List[Json]:
        """Completed runs of one workflow file for one event (and branch); an unknown workflow has none."""
        if query == TAG_QUERY:
            tag = self.newest_tag_name()
            if tag is None:
                return []
            query = RunQuery("push", tag)
        params = {"event": query.event, "status": "completed", "per_page": RUNS_PER_QUERY}
        if query.branch:
            params["branch"] = query.branch
        path = f"/repos/{self.repo}/actions/workflows/{urllib.parse.quote(file)}/runs?{urllib.parse.urlencode(params)}"
        status, body = self.api.request("GET", path, None)
        if status == 404:
            return []
        if status != 200 or not isinstance(body, dict):
            raise self._refusal(f"cannot list the {query.event} runs of {file}", status, body)
        return list(body.get("workflow_runs") or [])

    def watched_runs(self, wf: ScheduledWorkflowFile) -> Dict[RunQuery, List[Json]]:
        """The completed runs of every query that judges ``wf``: one API call per query."""
        return {query: self.query_runs(wf.file, query) for query in wf.queries}

    def newest_tag_name(self) -> Optional[str]:
        """The newest ``v*`` tag, looked up once per sweep: tag runs are asked as ``branch=<tag>``."""
        if not self._tag_read:
            self._tag_read = True
            self._tag = self._find_newest_tag()
        return self._tag

    def _find_newest_tag(self) -> Optional[str]:
        names: List[str] = []
        for page in range(1, MAX_TAG_PAGES + 1):
            path = f"/repos/{self.repo}/git/matching-refs/tags/v?per_page=100&page={page}"
            status, body = self.api.request("GET", path, None)
            if status == 404:
                break
            if status != 200 or not isinstance(body, list):
                raise self._refusal("cannot list the release tags", status, body)
            names += [str(ref.get("ref", "")).removeprefix("refs/tags/") for ref in body]
            if len(body) < 100:
                break
        else:
            self.problems.append(
                f"release tag listing stopped at {MAX_TAG_PAGES} full pages; a newer tag may be missed"
            )
        return newest_tag(names)

    def rate_remaining(self) -> Optional[int]:
        """Core requests left (``GET /rate_limit`` costs none); None when the answer cannot be read."""
        status, body = self.api.request("GET", "/rate_limit", None)
        try:
            return int(body["resources"]["core"]["remaining"]) if status == 200 else None
        except (KeyError, TypeError, ValueError):
            return None

    def workflow_age_days(self, file: str, now: Optional[datetime] = None) -> int:
        """Whole days since GitHub registered the workflow (``created_at``); 0 when not on the default branch."""
        path = f"/repos/{self.repo}/actions/workflows/{urllib.parse.quote(file)}"
        status, body = self.api.request("GET", path, None)
        if status == 404:
            return 0
        if status != 200 or not isinstance(body, dict) or not body.get("created_at"):
            raise self._refusal(f"cannot read the workflow {file}", status, body)
        created = datetime.fromisoformat(str(body["created_at"]).replace("Z", "+00:00"))
        return ((now or datetime.now(timezone.utc)) - created).days

    def failure_of(self, run_id: int) -> Failure:
        try:
            return first_failed_job(self.api.run_jobs(run_id))
        except WatchdogApiError as exc:
            kind = RateLimited if exc.status in RATE_LIMIT_STATUSES else self.error
            raise kind(str(exc)) from exc

    def all_open_issues(self) -> List[Json]:
        """Every open issue (never a PR) in one listing; a partial listing is refused, not acted on."""
        items, complete = list_issues(self, {"state": "open"}, max_pages=MAX_ISSUE_PAGES)
        if not complete:
            raise self.error(f"more than {MAX_ISSUE_PAGES} pages of open issues; refusing to act on a partial list")
        return items

    def milestone_number(self) -> Optional[int]:
        """The goal milestone's number by title, looked up once per run; None (and a problem) when absent."""
        if not self._milestone_read:
            self._milestone_read = True
            self._milestone = self._find_milestone()
            if self._milestone is None:
                self.problems.append(f"no open milestone titled {MILESTONE_TITLE!r}; issues are opened without one")
        return self._milestone

    def _find_milestone(self) -> Optional[int]:
        try:
            query = urllib.parse.urlencode({"state": "open", "per_page": MILESTONE_PAGE_SIZE})
            for item in self.call("GET", f"/repos/{self.repo}/milestones?{query}"):
                if item.get("title") == MILESTONE_TITLE:
                    return int(item["number"])
        except SweepError as exc:
            self.problems.append(f"cannot list milestones: {exc}")
        return None

    def attach_to_umbrella(self, umbrella: Optional[Json], issue: Json) -> None:
        """Make ``issue`` a native sub-issue of the umbrella (by the issue's numeric id, not its number)."""
        if umbrella is None:
            return
        path = f"/repos/{self.repo}/issues/{umbrella['number']}/sub_issues"
        try:
            self.call("POST", path, {"sub_issue_id": issue["id"]}, ok=(201,))
        except SweepError as exc:
            self.problems.append(f"#{issue['number']} is not attached to the umbrella: {exc}")

    def comment(self, number: int, body: str) -> None:
        self.call("POST", f"/repos/{self.repo}/issues/{number}/comments", {"body": body}, ok=(201,))


@dataclass(frozen=True)
class Outcome:
    file: str
    state: str
    action: str
    issue: Optional[int] = None
    note: str = ""

    def line(self) -> str:
        return "\t".join([self.file, self.state, self.action, f"#{self.issue}" if self.issue else "-", self.note])


Done = Tuple[str, Optional[int]]


def _open(
    client: SweepClient,
    wf: ScheduledWorkflowFile,
    verdict: Verdict,
    targets: Targets,
    age: Optional[int],
    dry_run: bool,
) -> Done:
    run = verdict.run
    failure = client.failure_of(run["id"]) if run else Failure()
    if dry_run:
        return ACTION_OPEN, None
    payload: Json = {
        "title": issue_title(wf),
        "body": issue_body(wf, run, failure, age),
        "labels": [*ISSUE_LABELS, PHASE_LABEL],
    }
    milestone = client.milestone_number()
    if milestone is not None:
        payload["milestone"] = milestone
    created = client.call("POST", f"/repos/{client.repo}/issues", payload, ok=(201,))
    client.attach_to_umbrella(targets.umbrella, created)
    return ACTION_OPEN, created["number"]


def _update(
    client: SweepClient,
    wf: ScheduledWorkflowFile,
    verdict: Verdict,
    issue: Json,
    human: bool,
    age: Optional[int],
    dry_run: bool,
) -> Done:
    number, run = issue["number"], verdict.run
    if run_key(run) in reported_keys(marker_events(issue, client.comments(number))):
        return ACTION_ALREADY, number
    failure = client.failure_of(run["id"]) if run else Failure()
    if not dry_run:
        client.comment(number, failure_comment(wf, run, failure, age, human))
    return ACTION_UPDATE, number


def _close(client: SweepClient, wf: ScheduledWorkflowFile, run: Json, issue: Json, dry_run: bool) -> Done:
    """Close first, comment second: a failed close leaves nothing posted, so the next sweep cannot double the note."""
    number = issue["number"]
    if not dry_run:
        client.call("PATCH", f"/repos/{client.repo}/issues/{number}", {"state": "closed", "state_reason": "completed"})
        client.comment(number, passing_comment(wf, run))
    return ACTION_CLOSE, number


def _recover(client: SweepClient, wf: ScheduledWorkflowFile, run: Json, issue: Json, dry_run: bool) -> Done:
    """A person's issue is never closed: one note, and only when our own last word there was a failure."""
    number = issue["number"]
    if not last_word_is_failure(marker_events(issue, client.comments(number))):
        return ACTION_NONE, number
    if not dry_run:
        client.comment(number, passing_comment(wf, run, human=True))
    return ACTION_RECOVER, number


def _apply(
    client: SweepClient,
    wf: ScheduledWorkflowFile,
    verdict: Verdict,
    targets: Targets,
    issue: Optional[Json],
    human: bool,
    age: Optional[int],
    dry_run: bool,
) -> Done:
    action, run = plan_for(verdict, issue, human), verdict.run
    if action == ACTION_OPEN:
        return _open(client, wf, verdict, targets, age, dry_run)
    if issue is None:
        return ACTION_NONE, None
    if not human and not dry_run and action != ACTION_CLOSE and not has_parent(issue):
        client.attach_to_umbrella(targets.umbrella, issue)  # an earlier attach failed: retry it
    if action == ACTION_UPDATE:
        return _update(client, wf, verdict, issue, human, age, dry_run)
    if run is not None and action == ACTION_CLOSE:
        return _close(client, wf, run, issue, dry_run)
    if run is not None and action == ACTION_RECOVER:
        return _recover(client, wf, run, issue, dry_run)
    return ACTION_NONE, issue["number"]


def workflow_verdict(client: SweepClient, wf: ScheduledWorkflowFile) -> Tuple[Verdict, Optional[int]]:
    """The verdict over every watched event; a cron workflow's empty schedule stream is dated by its own age."""
    by_query = client.watched_runs(wf)
    verdict = combined_verdict(run for runs in by_query.values() for run in runs)
    schedule = verdict_of(by_query.get(SCHEDULE_QUERY, []))
    # Only a cron-scheduled workflow is expected to have run; one that waits for pushes or issues may never have.
    needs_age = wf.scheduled and schedule.state == STATE_NEVER_RUN and verdict.state != STATE_FAILING
    age = client.workflow_age_days(wf.file) if needs_age else None
    return settle_schedule(verdict, schedule, age), age


def handle_workflow(
    client: SweepClient, wf: ScheduledWorkflowFile, targets: Targets, dry_run: bool, budget: Optional[OpenBudget] = None
) -> Outcome:
    verdict, age = workflow_verdict(client, wf)
    own = targets.own.get(wf.file)
    human = None if own else targets.human.get(wf.file)
    if budget is not None and budget.left <= 0 and plan_for(verdict, own or human, human is not None) == ACTION_OPEN:
        logger.warning("%s: not opened, the cap of %s new trackers is reached; next sweep", wf.file, MAX_NEW_ISSUES)
        return Outcome(wf.file, verdict.state, ACTION_DEFER, None, "deferred: new-tracker cap reached")
    done, number = _apply(client, wf, verdict, targets, own or human, human is not None, age, dry_run)
    if budget is not None and done == ACTION_OPEN:
        budget.left -= 1
    shown = f"would-{done}" if dry_run and done in WRITING_ACTIONS else done
    note = never_run_note(verdict.state, age) if wf.scheduled else ""
    if note:
        logger.warning("%s: %s", wf.file, note)
    return Outcome(wf.file, verdict.state, shown, number, note)


def _run_all(
    client: SweepClient, workflows: Sequence[ScheduledWorkflowFile], targets: Targets, dry_run: bool
) -> Tuple[List[Outcome], List[str]]:
    """Each workflow on its own; ``MAX_RATE_ERRORS`` quota refusals in a row end the sweep."""
    outcomes: List[Outcome] = []
    errors: List[str] = []
    budget, streak = OpenBudget(), 0
    for wf in workflows:
        try:
            outcomes.append(handle_workflow(client, wf, targets, dry_run, budget))
            streak = 0
        except SweepError as exc:
            errors.append(f"{wf.file}: {exc}")
            streak = streak + 1 if isinstance(exc, RateLimited) else 0
            if streak >= MAX_RATE_ERRORS:
                errors.append(f"aborted after {streak} rate-limit refusals in a row; the rest wait for the next sweep")
                break
    return outcomes, errors


def sweep_scheduled_failures(
    client: SweepClient, workflows: Sequence[ScheduledWorkflowFile], dry_run: bool
) -> Tuple[List[Outcome], List[str]]:
    """Every workflow handled on its own: one API failure is reported and the rest still run."""
    remaining = client.rate_remaining()
    if remaining is not None and remaining < MIN_RATE_REMAINING:
        return [], [f"sweep skipped: {remaining} API requests left, fewer than the {MIN_RATE_REMAINING} it needs"]
    files = [wf.file for wf in workflows]
    targets = build_targets(client.all_open_issues(), files)
    if targets.umbrella is None:
        client.problems.append("no open issue carries the umbrella marker; new issues are not attached to one")
    for file in sorted(set(targets.own) - set(files)):
        logger.warning("#%s is open for %s, no longer scheduled; left to a person", targets.own[file]["number"], file)
    outcomes, errors = _run_all(client, workflows, targets, dry_run)
    return outcomes, [*client.problems, *errors]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="read everything, write no issue or comment")
    args = parser.parse_args(argv)
    workflows, problems = scan_workflows()
    if not workflows:
        logger.error("no watched workflow found under %s; refusing to report a clean sweep", WORKFLOW_DIR)
        return 1
    try:
        outcomes, errors = sweep_scheduled_failures(SweepClient(build_api()), workflows, args.dry_run)
    except (IssueApiError, WatchdogError) as exc:
        logger.error("%s", exc)
        return 1
    sys.stdout.write("workflow\tstate\taction\tissue\tnote\n")
    sys.stdout.write("".join(f"{outcome.line()}\n" for outcome in outcomes))
    for problem in [*problems, *errors]:
        logger.error("%s", problem)
    return 1 if problems or errors else 0


if __name__ == "__main__":
    sys.exit(main())
