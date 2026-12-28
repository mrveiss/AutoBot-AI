#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Warn when the restored per-test durations were measured too long ago (#22743).

Readers touch the Actions cache entry on every pull request, so it is never evicted, and a
test-durations.yml that fails every week would leave the splitters on stale timings with no signal.
The age therefore comes from the stamp saved WITH the durations (never from the cache's last-access
time), and a stale or unstamped entry is reported as a warning and a step-summary line.

This script never fails: a scheduled-job problem must not turn pull requests red.
Stamp format, two ``key=value`` lines: ``measured_at=<UTC epoch seconds>`` and ``run_url=<measuring run>``.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

#: The rot floor: an entry measured longer ago than this many days is reported.
MAX_AGE_DAYS = 90
SECONDS_PER_DAY = 86400


def parse_stamp(text: str) -> tuple[int | None, str]:
    """Return (measured_at epoch or None when absent or malformed, run url or empty)."""
    fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    try:
        measured_at = int(fields.get("measured_at", "").strip())
    except ValueError:
        measured_at = None
    return measured_at, fields.get("run_url", "").strip()


def assess(restored: bool, stamp_text: str | None, now: int) -> str | None:
    """The warning text for this restored entry, or None when nothing needs saying."""
    if not restored:
        return None
    measured_at, run_url = parse_stamp(stamp_text or "")
    if measured_at is None:
        return "the restored test durations carry no measurement stamp, so their age is unknown"
    if measured_at - now > SECONDS_PER_DAY:  # a stamp from the future cannot date the entry; never read it as fresh
        return "the restored test durations carry a measurement stamp in the future, so their age is unknown"
    age_days = max(0, now - measured_at) // SECONDS_PER_DAY
    if age_days <= MAX_AGE_DAYS:
        return None
    return (
        f"the restored test durations are {age_days} days old (floor {MAX_AGE_DAYS}); "
        f"the last successful save was {run_url or 'an unrecorded run'}"
    )


def _read_stamp(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stamp", type=Path, required=True)
    parser.add_argument("--restored", choices=("true", "false"), required=True)
    parser.add_argument("--now", type=int, default=None, help="UTC epoch seconds; defaults to the clock")
    args = parser.parse_args(argv)
    now = int(time.time()) if args.now is None else args.now
    message = assess(args.restored == "true", _read_stamp(args.stamp), now)
    if message:
        sys.stdout.write(f"::warning::{message}\n")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(f"Stale test durations: {message}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
