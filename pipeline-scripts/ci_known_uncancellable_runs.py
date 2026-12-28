# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Workflow runs GitHub itself refuses to clear (#23480), and how the watchdog treats them.

``self-hosted-runner-health`` fails on a superseded predecessor (#13439) because a human can
force-cancel it. Six zero-job ghost runs cannot be cleared that way: GitHub refuses cancel,
force-cancel and DELETE for them, and only GitHub Support can remove them. Left unlisted they turn the
check red on every push to ``main`` with no action available to anyone here.

:data:`KNOWN_UNCANCELLABLE_RUNS` is the one home for those ids. Rules:

* **Shrink-only.** An entry may be removed, never added for convenience. An addition needs the same
  evidence #23480 holds: cancel, force-cancel and DELETE each refused.
* **Every entry names its issue** (the value), so the list never becomes an unexplained mute.
* **A listed run is still reported**, as a non-error line, so the watchdog never goes blind to it.
* **A stale entry fails the check** (:func:`known_uncancellable_report`): once GitHub clears the run or
  it leaves the queued/pending state, the entry must be deleted rather than silently mask a later fault.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple

from ci_run_supersession import (
    DEFAULT_SUPERSEDED_REPORTED,
    STUCK_QUEUE_STATUSES,
    superseded_report_lines,
    superseded_run_line,
)
from github_api import WatchdogApiError

# Run id -> the issue that records why it cannot be cleared here. Shrink-only; see the module docstring.
KNOWN_UNCANCELLABLE_RUNS: Dict[int, int] = {
    47899930009: 23480,
    47900100592: 23480,
    47899663536: 23480,
    47899581207: 23480,
    47899579238: 23480,
    47899575892: 23480,
}

HTTP_NOT_FOUND = 404


def _stale_reason(api: Any, run_id: int) -> str:
    """Why the entry for *run_id* must be deleted or cannot be judged; ``""`` while it still holds."""
    try:
        run = api.get_run(run_id)
    except WatchdogApiError as exc:
        if exc.status == HTTP_NOT_FOUND:
            return "the run no longer exists (HTTP 404)"
        return f"its state is UNKNOWN, the fetch failed ({exc})"
    status = run.get("status")
    if status in STUCK_QUEUE_STATUSES:
        return ""
    return f"its status is {status!r}, no longer one of {'/'.join(sorted(STUCK_QUEUE_STATUSES))}"


def known_uncancellable_report(
    api: Any,
    superseded: Sequence[Dict[str, Any]],
    known: Mapping[int, int],
    now: datetime,
    run_url: Callable[[Dict[str, Any]], str],
) -> Tuple[List[Dict[str, Any]], List[str], List[Dict[str, Any]]]:
    """``(failing, lines, faults)`` for a scan's superseded runs against the *known* list.

    *failing* is *superseded* without the listed runs; each listed run seen is reported in *lines* as a
    non-error line. A fault is ``{"id": <run id>, "stale": <reason>}`` for an entry whose run is gone or no
    longer queued/pending; a fetch error other than 404 is a fault too, since an entry that cannot be
    verified is not assumed still valid. A non-empty *faults* fails the check.
    """
    failing = [run for run in superseded if run.get("id") not in known]
    seen = [run for run in superseded if run.get("id") in known]
    lines = [
        f"  known uncancellable, reported (#{known[r['id']]}): {superseded_run_line(r, now, run_url)}" for r in seen
    ]
    faults, fault_lines = _stale_entries(api, known)
    return failing, lines + fault_lines, faults


def _stale_entries(api: Any, known: Mapping[int, int]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Every listed entry is verified against GitHub: a stale or unverifiable one is a fault."""
    faults: List[Dict[str, Any]] = []
    lines: List[str] = []
    for run_id, issue in sorted(known.items()):
        reason = _stale_reason(api, run_id)
        if reason:
            faults.append({"id": run_id, "stale": reason})
            lines.append(
                f"::error::KNOWN_UNCANCELLABLE_RUNS entry {run_id} (#{issue}) is stale: {reason}. "
                "Delete it from pipeline-scripts/ci_known_uncancellable_runs.py."
            )
    if known and not faults:
        lines.append(f"Known-uncancellable list: {len(known)} entr(ies) checked, all still queued/pending.")
    return faults, lines


def supersession_verdict(
    api: Any,
    superseded: Sequence[Dict[str, Any]],
    population_size: int,
    now: datetime,
    grace: int,
    config: Mapping[str, Any],
    run_url: Callable[[Dict[str, Any]], str],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """``(faults, lines)`` for a supersession scan: unlisted superseded runs plus stale list entries."""
    known = config.get("known_uncancellable_runs") or {}
    failing, extra, stale = known_uncancellable_report(api, superseded, known, now, run_url)
    lines = superseded_report_lines(
        failing,
        population_size,
        api.repository,
        now,
        grace,
        run_url,
        reported_cap=config.get("max_superseded_reported", DEFAULT_SUPERSEDED_REPORTED),
        skipped_known=len(superseded) - len(failing),
    )
    return failing + stale, lines + extra
