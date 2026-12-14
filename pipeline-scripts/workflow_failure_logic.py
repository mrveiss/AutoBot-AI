#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The pure half of the workflow-failure sweep: which events a workflow is judged on, and the verdict (#22730).

Split from ``scheduled_failure_report.py`` (IO, plan and sweep) to keep both under the file ceiling. No network,
no files: ``run_queries`` reads a parsed ``on`` value, ``combined_verdict`` reads run dicts.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

from scheduled_failure_issues import NEVER_RUN_DAYS, Json, RunQuery

from autobot_shared.env_utils import env_int_clamped

# Completed runs read per (workflow, event) query; small on purpose: the verdict is the newest decisive run (#22730).
RUNS_PER_QUERY = env_int_clamped("WORKFLOW_FAILURE_RUNS_PER_QUERY", 5, min_v=1, max_v=100)
# Branches whose push runs count (the default and the release branch); tag pushes are matched by TAG_RE.
REPORT_BRANCHES: Tuple[str, ...] = tuple(
    b.strip() for b in os.environ.get("WORKFLOW_FAILURE_BRANCHES", "main,release").split(",") if b.strip()
)
DEFAULT_BRANCH = REPORT_BRANCHES[0]
TAG_RE = re.compile(r"^v\d")
TAG_STREAM = "tag"
# Events that are never a verdict: pull-request CI is judged on the PR, a reusable workflow on its caller.
PR_EVENTS: FrozenSet[str] = frozenset(
    {
        "pull_request",
        "pull_request_target",
        "pull_request_review",
        "pull_request_review_comment",
        "merge_group",
        "workflow_call",
    }
)
# Events whose runs are on a branch: asked with ``branch=`` so feature-branch runs cannot crowd out the window.
BRANCH_EVENTS: FrozenSet[str] = frozenset({"workflow_dispatch", "workflow_run"})
# The unfiltered push query is the marker for "the newest tag": the client resolves it to ``branch=<tag>``.
TAG_QUERY = RunQuery("push")

FAILING_CONCLUSIONS: FrozenSet[str] = frozenset({"failure", "timed_out", "startup_failure"})
PASSING_CONCLUSIONS: FrozenSet[str] = frozenset({"success"})

STATE_FAILING = "failing"
STATE_PASSING = "passing"
STATE_NEVER_RUN = "never-run"
STATE_NEVER_FIRED = "never-fired"
STATE_INCONCLUSIVE = "inconclusive"


def triggers_of(doc: Any) -> Any:
    """The ``on`` value of a parsed workflow; PyYAML reads the unquoted key ``on`` as ``True``."""
    if not isinstance(doc, dict):
        return None
    return doc[True] if True in doc else doc.get("on")


def triggers_declare_schedule(triggers: Any) -> bool:
    """True when the map form carries a ``schedule`` entry with a cron; string and list forms never do."""
    if not isinstance(triggers, dict):
        return False
    entries = triggers.get("schedule")
    if not isinstance(entries, list):
        return False
    return any(isinstance(entry, dict) and entry.get("cron") for entry in entries)


def event_names(triggers: Any) -> List[str]:
    """The event names of an ``on`` value in its string, list and map forms."""
    if isinstance(triggers, str):
        return [triggers]
    if isinstance(triggers, list):
        return [event for event in triggers if isinstance(event, str)]
    return [event for event in triggers if isinstance(event, str)] if isinstance(triggers, dict) else []


def _queries_for(event: str, triggers: Any) -> List[RunQuery]:
    if event == "push":
        queries = [RunQuery(event, branch) for branch in REPORT_BRANCHES]
        has_tags = isinstance(triggers, dict) and isinstance(triggers.get("push"), dict) and "tags" in triggers["push"]
        return [*queries, TAG_QUERY] if has_tags else queries
    return [RunQuery(event, DEFAULT_BRANCH if event in BRANCH_EVENTS else None)]


def run_queries(triggers: Any) -> Tuple[RunQuery, ...]:
    """The run filters that judge a workflow: every non-PR event it declares (a cron-less schedule never fires).

    ``workflow_dispatch`` is the lowest-value stream (a person ran it by hand) and costs a call on 60 of 64 workflows,
    so it is asked only when the workflow has no other event.
    """
    found: List[RunQuery] = []
    for event in event_names(triggers):
        if event in PR_EVENTS or (event == "schedule" and not triggers_declare_schedule(triggers)):
            continue
        found.extend(_queries_for(event, triggers))
    others = [query for query in found if query.event != "workflow_dispatch"]
    return tuple(others or found)


def tag_version_key(name: str) -> Tuple[int, ...]:
    """``v0.10.0`` sorts after ``v0.9.0``: the numbers of a tag name, never the string order."""
    return tuple(int(part) for part in re.findall(r"\d+", name))


def newest_tag(names: Iterable[str]) -> Optional[str]:
    return max((name for name in names if TAG_RE.match(name)), key=tag_version_key, default=None)


@dataclass(frozen=True)
class Verdict:
    state: str
    run: Optional[Json] = None


def verdict_of(runs: Iterable[Json]) -> Verdict:
    """The state of a workflow from its completed scheduled runs, newest decisive run first."""
    ordered = sorted(runs, key=lambda run: run.get("created_at") or "", reverse=True)
    for run in ordered:
        conclusion = run.get("conclusion")
        if conclusion in FAILING_CONCLUSIONS:
            return Verdict(STATE_FAILING, run)
        if conclusion in PASSING_CONCLUSIONS:
            return Verdict(STATE_PASSING, run)
    return Verdict(STATE_INCONCLUSIVE if ordered else STATE_NEVER_RUN)


def stream_of(run: Json) -> str:
    """The stream a run belongs to: its event, with push runs split by branch and every tag in one stream."""
    event = run.get("event") or ""
    if event != "push":
        return event
    branch = run.get("head_branch") or ""
    return TAG_STREAM if TAG_RE.match(branch) else branch


_STATE_RANK = {STATE_FAILING: 3, STATE_PASSING: 2, STATE_INCONCLUSIVE: 1, STATE_NEVER_RUN: 0}


def combined_verdict(runs: Iterable[Json]) -> Verdict:
    """Failing while ANY stream's newest decisive run fails, so one event passing cannot hide another failing."""
    streams: Dict[str, List[Json]] = {}
    for run in runs:
        streams.setdefault(stream_of(run), []).append(run)
    verdicts = [verdict_of(group) for group in streams.values()] or [verdict_of([])]
    best = max(_STATE_RANK[v.state] for v in verdicts)
    top = [v for v in verdicts if _STATE_RANK[v.state] == best]
    return max(top, key=lambda v: (v.run or {}).get("created_at") or "")


def settle(verdict: Verdict, age_days: Optional[int], threshold: int = NEVER_RUN_DAYS) -> Verdict:
    """A workflow that never ran and that GitHub has known for more than ``threshold`` days has never FIRED."""
    if verdict.state == STATE_NEVER_RUN and age_days is not None and age_days > threshold:
        return Verdict(STATE_NEVER_FIRED)
    return verdict


def settle_schedule(verdict: Verdict, schedule: Verdict, age_days: Optional[int]) -> Verdict:
    """A cron workflow whose own schedule stream is empty is judged by age even when other events ran (#21592).

    A failing workflow stays failing; otherwise an empty schedule stream older than the threshold has never FIRED,
    however many passing pushes or dispatches the other streams hold.
    """
    if verdict.state == STATE_FAILING or schedule.state != STATE_NEVER_RUN:
        return verdict
    settled = settle(schedule, age_days)
    return settled if settled.state == STATE_NEVER_FIRED else verdict
