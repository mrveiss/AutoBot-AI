# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
How many python-suite shards the self-hosted pool can take right now (#22912).

``pool_slots = clamp(HEAVY_RUNNER_CAPACITY - busy, 0, matrix size)`` where ``busy`` is the number of jobs
``queued`` or ``in_progress`` on the ``autobot-heavy`` label, read live. ``ci.yml`` routes shard ``i`` to the pool
only while ``i <= pool_slots``, so the pool takes the load whenever it is on and free, and the hosted runners take
the rest in parallel. The self-hosted job test is the watchdog's own (``ci_dispatch_labels``), not a second one.

Slots are not reserved across concurrent runs: two runs reading the pool at the same instant may both count the same
free slot. Over-subscription only queues the extra shard on the pool (it starts when a runner frees); it never
overflows or fails, so no reservation system is kept.

Any API error yields 0 slots (hosted): an unknown pool is never read as an idle one.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_dispatch_labels import job_is_self_hosted  # noqa: E402
from github_api import GitHubApi, WatchdogError, build_api  # noqa: E402

HEAVY_LABEL = "autobot-heavy"
DEFAULT_CAPACITY = 2
MATRIX_SIZE = 8
# Runs whose jobs are read per status; the pool is small, so a deep scan buys nothing.
MAX_RUN_LOOKUPS = 30
BUSY_STATUSES = ("in_progress", "queued")


def job_on_heavy_pool(job: Dict[str, Any]) -> bool:
    labels = [str(label).lower() for label in (job.get("labels") or [])]
    return job_is_self_hosted(job) and HEAVY_LABEL in labels


def busy_jobs(api: GitHubApi, max_lookups: int = MAX_RUN_LOOKUPS) -> int:
    """Jobs queued or in progress on the pool; raises ``WatchdogError`` when any read fails."""
    busy = 0
    for status in BUSY_STATUSES:
        for run in api.recent_runs(per_page=100, run_status=status)[:max_lookups]:
            busy += sum(
                1
                for job in api.run_jobs(int(run["id"]))
                if job.get("status") in BUSY_STATUSES and job_on_heavy_pool(job)
            )
    return busy


def parse_capacity(raw: Optional[str]) -> int:
    text = (raw or "").strip()
    return int(text) if text.isdigit() and len(text) <= 3 else DEFAULT_CAPACITY


def pool_slots(capacity: int, busy: int, matrix_size: int = MATRIX_SIZE) -> int:
    return max(0, min(capacity - busy, matrix_size))


def compute_slots(api: Optional[GitHubApi], capacity: int, matrix_size: int = MATRIX_SIZE) -> int:
    """The slots free now; 0 on any failure to read the pool."""
    try:
        if api is None:
            return 0
        return pool_slots(capacity, busy_jobs(api), matrix_size)
    except (WatchdogError, ValueError, KeyError, TypeError) as exc:
        sys.stderr.write(f"heavy pool unreadable, routing hosted: {exc}\n")
        return 0


def main(argv: Sequence[str] = ()) -> int:
    capacity = parse_capacity(os.environ.get("HEAVY_RUNNER_CAPACITY"))
    try:
        api: Optional[GitHubApi] = build_api()
    except WatchdogError as exc:
        sys.stderr.write(f"no API client, routing hosted: {exc}\n")
        api = None
    sys.stdout.write(f"slots={compute_slots(api, capacity)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
