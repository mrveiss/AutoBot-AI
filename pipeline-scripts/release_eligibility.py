#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Refuse to promote a main SHA that is not releasable (#22979, owner decision 2026-12-09: carry, but not releasable).

ci.yml publishes the ``release-eligible`` commit status on every push to main: success for a full run or a tip match
of a green stack run; failure for an intermediate commit of a landing (its tree was never tested on its own).

THE RULE (``decide``), fail closed:
* ``release-eligible`` success                          -> eligible
* ``release-eligible`` failure/error/pending            -> refused
* no ``release-eligible`` status at all (LEGACY RULE)   -> eligible ONLY if the commit is older than
  ``RELEASE_ELIGIBLE_CUTOVER`` (before the status existed, so absence cannot mean "not eligible") AND every ci.yml
  run on that SHA concluded success (all required contexts green). A SHA at or after the cutover with no status is
  refused: a missing publisher is not a pass.

Usage: ``release_eligibility.py --sha <sha> [--with-open-release-pr-heads]``; exit 0 eligible, 1 refused (reason on
stdout), 2 unreadable (also a refusal: the caller must not promote). The flag also checks the ACTUAL head of every open
main-headed release PR (it may hold a main commit newer than ``--sha``); the lookup lives here, not in the workflow
shell, so the PR mechanism stays in the scripts (#16246).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from github_api import GitHubApi, WatchdogError, build_api  # noqa: E402

CONTEXT = "release-eligible"
CI_WORKFLOW_PATH = ".github/workflows/ci.yml"
# The first instant a main push is guaranteed to carry the status: the repo variable RELEASE_ELIGIBLE_CUTOVER, set to
# the merge time of the change that added it. Unset fails safe to the legacy rule (every SHA judged by its ci.yml runs).
CUTOVER = os.environ.get("RELEASE_ELIGIBLE_CUTOVER", "").strip()
if not CUTOVER:
    sys.stderr.write("WARNING: RELEASE_ELIGIBLE_CUTOVER is unset: a SHA with no status gets the legacy rule\n")


def latest_state(statuses: Sequence[Dict[str, Any]]) -> Tuple[str, str]:
    """(state, description) of the newest ``release-eligible`` status, or ("", "") when there is none."""
    for entry in statuses:  # the API lists newest first
        if entry.get("context") == CONTEXT:
            return str(entry.get("state") or ""), str(entry.get("description") or "")
    return "", ""


def all_ci_runs_green(runs: Sequence[Dict[str, Any]]) -> bool:
    ci_runs = [r for r in runs if str(r.get("path") or "").startswith(CI_WORKFLOW_PATH)]
    return bool(ci_runs) and all(r.get("conclusion") == "success" for r in ci_runs)


def decide(state: str, description: str, commit_date: str, runs: Sequence[Dict[str, Any]]) -> Tuple[bool, str]:
    if state == "success":
        return True, f"{CONTEXT} success: {description}"
    if state:
        return False, f"{CONTEXT} is {state}: {description}"
    if (not CUTOVER or (commit_date and commit_date < CUTOVER)) and all_ci_runs_green(runs):
        return True, f"legacy SHA (committed {commit_date}, cutover {CUTOVER or 'unset'}) with every ci.yml run green"
    return False, f"no {CONTEXT} status and the SHA is not a green legacy SHA (cutover {CUTOVER or 'unset'})"


def check(api: GitHubApi, sha: str) -> Tuple[bool, str]:
    state, description = latest_state(api.commit_statuses(sha))
    if state:
        return decide(state, description, "", [])
    runs: List[Dict[str, Any]] = api.runs_for_sha(sha)
    return decide("", "", api.commit_date(sha), runs)


def open_release_pr_heads(api: GitHubApi) -> List[str]:
    """Head SHAs of the open PRs into ``release`` whose head is this repository's ``main`` branch."""
    label = f"{api.repository.split('/')[0]}:main"
    return [
        str(pr["head"]["sha"]) for pr in api.open_pull_requests("release") if pr.get("head", {}).get("label") == label
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exit 0 only if a main SHA may be promoted to release.")
    parser.add_argument("--sha", required=True)
    parser.add_argument("--with-open-release-pr-heads", action="store_true")
    args = parser.parse_args(argv)
    try:
        api = build_api()
        shas = [args.sha] + (open_release_pr_heads(api) if args.with_open_release_pr_heads else [])
        verdicts = [(sha, *check(api, sha)) for sha in shas]
    except WatchdogError as exc:
        print(f"release-eligibility: cannot decide, refusing: {exc}")  # noqa: print
        return 2
    for sha, ok, reason in verdicts:
        print(f"release-eligibility: {'ELIGIBLE' if ok else 'REFUSED'} {sha[:12]}: {reason}")  # noqa: print
    return 0 if all(ok for _, ok, _ in verdicts) else 1


if __name__ == "__main__":
    sys.exit(main())
