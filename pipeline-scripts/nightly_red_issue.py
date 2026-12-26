#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Open or update the ONE ``ci-nightly-red`` issue for a red nightly full suite (#23643).

``scheduled-nightly-suite.yml`` runs this after its suite fails. A stacked run selects only the tests its diff reaches,
so a red nightly on main is a selector miss or a broken main. Stack builds will wait on this issue once the stack
tool's refusal (dev-skills#349) lands.

The body carries the scheduled-failure sweep's markers (``scheduled_failure_issues.py``): the sweep then reports on
this issue instead of opening a second one, and does not repeat a run already recorded here. Where the sweep opened
its own tracker first, the report goes there and that tracker gets the ``ci-nightly-red`` label.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from typing import Callable, List, Optional, Sequence, Tuple

from scheduled_failure_issues import (  # noqa: E402
    ISSUE_LABELS,
    MILESTONE_TITLE,
    RUN_MARKER,
    TRACKS_MARKER,
    marker_file,
)
from targeted_tests import pytest_failures  # noqa: E402

from autobot_shared.env_utils import env_str  # noqa: E402
from autobot_shared.paths import project_root  # noqa: E402

# The retry helper is a plain module, not a package (#22830). The workflow sets PYTHONPATH to the checkout root.
sys.path.insert(0, str(project_root() / "scripts" / "lib"))

from gh_retry import run_gh  # noqa: E402

LABEL = "ci-nightly-red"
WORKFLOW_FILE = "scheduled-nightly-suite.yml"
TITLE = "Nightly full suite is red on main"
#: One report's own line, under the sweep's run marker: a workflow re-run keeps the run id and raises the attempt.
ATTEMPT_MARKER = "<!-- ci-nightly-red-attempt:{run_id}.{attempt} -->"
#: The most failing test ids one report lists; the rest are counted.
MAX_LISTED = 100
#: The issue's phase and its lasting parent, the open engineering-platform umbrella.
PHASE_LABEL = env_str("NIGHTLY_RED_PHASE_LABEL", "phase:M5.7")
PARENT_ISSUE = env_str("NIGHTLY_RED_PARENT_ISSUE", "19537")
#: The timestamp GitHub puts before every job-log line.
_STAMP = re.compile(r"^\S+Z ", re.MULTILINE)

#: ``run(args, landed=None) -> stdout``; a call that is not safe to repeat passes ``landed`` (see ``gh_retry``).
Gh = Callable[..., str]


def gh(args: Sequence[str], landed: Optional[Callable[[], bool]] = None) -> str:
    """Run ``gh``, retried while transient; a failure raises, so an unwritten report turns the job red."""
    return run_gh(args, landed=landed).stdout


def failing_ids(log: str) -> List[str]:
    """The failing test ids in one job log. A parameter list is cut: its text is test data, not a name."""
    found = (test.split("[", 1)[0] for test in pytest_failures(_STAMP.sub("", log)))
    return [test for test in found if ".py" in test]


def failures(run: Gh, repo: str, run_id: str) -> Tuple[List[str], List[str]]:
    """``(failed job names, failing test ids)`` of the run. An unreadable log loses its ids, never the report."""
    query = '.jobs[] | select(.conclusion == "failure") | "\\(.id)\\t\\(.name)"'
    listing = run(["api", "--paginate", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100", "--jq", query])
    jobs, tests = [], []
    for job_id, _, name in (line.partition("\t") for line in listing.splitlines() if line):
        jobs.append(name)
        try:
            tests += failing_ids(run(["api", f"repos/{repo}/actions/jobs/{job_id}/logs"]))
        except subprocess.CalledProcessError as error:
            sys.stdout.write(f"::warning::log of job {job_id} is unreadable: exit {error.returncode}\n")
    return jobs, sorted(set(tests))


def report_text(run_url: str, run_id: str, attempt: str, sha: str, jobs: Sequence[str], tests: Sequence[str]) -> str:
    """One report of one red run attempt: the issue's body, or a comment on it."""
    listed = [f"- `{test}`" for test in tests[:MAX_LISTED]] or ["- none read from the job logs; open the run"]
    if len(tests) > MAX_LISTED:
        listed.append(f"- and {len(tests) - MAX_LISTED} more")
    lines = [
        RUN_MARKER.format(key=run_id),
        ATTEMPT_MARKER.format(run_id=run_id, attempt=attempt),
        f"The nightly full suite failed on main at `{sha}`: {run_url}",
        "",
        f"Failed jobs: {', '.join(jobs) or 'not determined'}",
        "",
        "Failing tests:",
        *listed,
    ]
    return "\n".join(lines) + "\n"


def nightly_issue_body(report: str) -> str:
    return (
        f"{TRACKS_MARKER.format(file=WORKFLOW_FILE)}\n{report}\n"
        "Stack builds will wait once dev-skills#349 lands. Close this once main's suite is green again.\n\n"
        f"Parent: #{PARENT_ISSUE}\n"
    )


def attach_to_parent(run: Gh, repo: str, url: str) -> None:
    """Make the new issue a native sub-issue; a refusal is a warning, since the issue and its body line exist."""
    try:
        number = url.rsplit("/", 1)[-1]
        child = run(["api", f"repos/{repo}/issues/{number}", "--jq", ".id"]).strip()
        subs = f"repos/{repo}/issues/{PARENT_ISSUE}/sub_issues"

        def landed() -> bool:
            return child in run(["api", "--paginate", f"{subs}?per_page=100", "--jq", ".[].id"]).split()

        run(["api", "-X", "POST", subs, "-F", f"sub_issue_id={child}"], landed=landed)
    except subprocess.CalledProcessError as error:
        sys.stdout.write(f"::warning::not attached under #{PARENT_ISSUE}: exit {error.returncode}\n")


def sweep_tracker(run: Gh, repo: str) -> str:
    """The number of the sweep's own open issue for the nightly (the lowest, as the sweep picks), else ``""``."""
    path = f"repos/{repo}/issues?state=open&labels={','.join(ISSUE_LABELS)}&per_page=100"
    query = ".[] | select(.pull_request == null) | {number, body} | tojson"
    listing = run(["api", "--paginate", path, "--jq", query])
    issues = [json.loads(line) for line in listing.split("\n") if line]
    own = [issue["number"] for issue in issues if marker_file(issue["body"]) == WORKFLOW_FILE]
    return str(min(own)) if own else ""


def comment_once(run: Gh, repo: str, number: str, report: str) -> None:
    """Comment on the issue; before a retry, the report's attempt marker (line 2) is looked for in its comments."""
    marker = report.split("\n")[1]
    path = f"repos/{repo}/issues/{number}/comments?per_page=100"

    def landed() -> bool:
        return marker in run(["api", "--paginate", path, "--jq", ".[].body"])

    run(["issue", "comment", number, "--body", report], landed=landed)


def open_report(run: Gh, repo: str) -> str:
    """The URL of the newest open labelled issue, else ``""``.

    Read from the REST list: ``gh issue list --label`` asks the search index, which can miss a just-created issue.
    """
    path = f"repos/{repo}/issues?state=open&labels={LABEL}&per_page=100"
    query = ".[] | select(.pull_request == null) | .html_url"
    return run(["api", "--paginate", path, "--jq", query]).partition("\n")[0].strip()


def create_once(run: Gh, repo: str, create: Sequence[str]) -> str:
    """Open the issue and return its URL; before a retry, an open labelled issue is the one already made."""
    found: List[str] = []

    def landed() -> bool:
        url = open_report(run, repo)
        if url:
            found.append(url)
        return bool(url)

    out = run(create, landed=landed).strip()
    return found[0] if found else out


def publish_nightly_report(run: Gh, repo: str, report: str) -> str:
    """Comment on the open issue, or open it; returns what was done."""
    number = open_report(run, repo).rsplit("/", 1)[-1]
    if number:
        comment_once(run, repo, number, report)
        return f"commented on #{number}"
    run(["label", "create", LABEL, "--force", "--color", "B60205", "--description", "Nightly full suite red on main"])
    number = sweep_tracker(run, repo)
    if number:
        comment_once(run, repo, number, report)
        run(["issue", "edit", number, "--add-label", LABEL])
        return f"commented on the sweep's tracker #{number}"
    create = ["issue", "create", "--title", TITLE, "--body", nightly_issue_body(report), "--milestone", MILESTONE_TITLE]
    url = create_once(run, repo, [*create, "--label", f"{LABEL},bug,ci,{PHASE_LABEL}"])
    attach_to_parent(run, repo, url)
    return f"opened {url}"


def main() -> int:
    repo, run_id, sha = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_SHA"]
    attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{run_id}"
    jobs, tests = failures(gh, repo, run_id)
    sys.stdout.write(publish_nightly_report(gh, repo, report_text(url, run_id, attempt, sha, jobs, tests)) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
