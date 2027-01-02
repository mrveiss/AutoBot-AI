#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one ``pr-precheck-result`` of a ``pr-precheck.yml`` run: the tests' result and every job's result (#18499).

``targeted_tests.py verdict`` speaks for the selected tests only. This folds in the result of every job that judges the
pull request, so a red, cancelled or timed-out job never reads as ``pass``. No job is skipped on purpose, so anything
but ``success`` counts against the pull request. Stdlib only.

``conflict`` stays ``conflict``; else a job that did not succeed, a missing or foreign tests result, or jobs that
did not merge onto the same main (each looks main up on its own) is ``fail``;
else the tests' verdict stands (``nothing-to-check`` and ``too-broad`` are still not a pass).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Mapping, Optional, Sequence

VERDICTS = ("pass", "fail", "conflict", "nothing-to-check", "too-broad")
#: The verdicts that leave this run's last job green, as in ``targeted_tests.GREEN_VERDICTS``.
GREEN = ("pass", "nothing-to-check", "too-broad")


def combine(
    tests: Optional[dict], jobs: Mapping[str, str], pr: str, head_sha: str, mains: Optional[Mapping[str, str]] = None
) -> dict:
    """The tests' document with the jobs' results folded into ``verdict`` and ``failed``; ``jobs`` records them."""
    problems = [f"job {name}: {result or 'no result'}" for name, result in jobs.items() if result != "success"]
    if not jobs:
        problems.append("no job result was given")
    if mains is not None and (len(set(mains.values())) != 1 or "" in mains.values()):
        seen = ", ".join(f"{name}={sha or 'none'}" for name, sha in mains.items())
        problems.append(f"the jobs did not judge one merge with main: {seen or 'no commit given'}")
    if not tests or tests.get("head_sha") != head_sha or tests.get("verdict") not in VERDICTS:
        problems.append("tests: no result for this head")
        tests = {"selected": {}, "failed": [], "verdict": "fail", "notes": [], "steps": {}}
    verdict = tests["verdict"]
    if problems and verdict != "conflict":
        verdict = "fail"
    failed = list(tests.get("failed", [])) + problems
    return {**tests, "pr": pr, "head_sha": head_sha, "failed": failed, "verdict": verdict, "jobs": dict(jobs)}


def _read(path: str) -> Optional[dict]:
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pr", required=True)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--tests-result", required=True, help="the tests job's document; may be absent")
    parser.add_argument("--job", action="append", default=[], help="<job id>=<needs.<job id>.result>")
    parser.add_argument("--merged-main", action="append", default=[], help="<job id>=<main commit it merged onto>")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    jobs = dict(item.split("=", 1) for item in args.job)
    mains = dict(item.split("=", 1) for item in args.merged_main)
    result = combine(_read(args.tests_result), jobs, args.pr, args.head_sha, mains)
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0 if result["verdict"] in GREEN else 1


if __name__ == "__main__":
    sys.exit(main())
