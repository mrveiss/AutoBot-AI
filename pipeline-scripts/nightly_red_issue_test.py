# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``nightly_red_issue.py`` (#23643): one issue per red streak, naming tests, sharing the sweep's markers."""

from __future__ import annotations

import json
import subprocess

import nightly_red_issue as report
from scheduled_failure_issues import REPORT_MARKER, marker_events, tracked_workflow_files

LOG = (
    "2026-12-23T01:00:00.0000000Z FAILED autobot-backend/a_test.py::test_one[secret-value] - AssertionError\n"
    "2026-12-23T01:00:01.0000000Z ERROR repo_tests/b_test.py - ImportError\n"
    "2026-12-23T01:00:02.0000000Z ERROR something that is not a test\n"
)


def test_failing_ids_come_from_stamped_lines_without_parameter_text() -> None:
    assert report.failing_ids(LOG) == ["autobot-backend/a_test.py::test_one", "repo_tests/b_test.py"]


def test_an_unreadable_log_still_reports_the_job() -> None:
    def run(args):
        if args[-1].endswith("/logs"):
            raise subprocess.CalledProcessError(1, "gh")
        return "7\tsuite / python-suite shard 1/8\n"

    assert report.failures(run, "o/r", "1") == (["suite / python-suite shard 1/8"], [])


def _publish(open_issue: str, listing: str = "") -> list:
    calls: list = []

    def run(args):
        calls.append(list(args))
        if args[:2] == ["issue", "list"]:
            return open_issue
        if args[:2] == ["api", "--paginate"]:
            return listing
        if args[:2] == ["issue", "create"]:
            return "https://github.com/o/r/issues/77\n"
        return "9001\n" if args[-1] == ".id" else ""

    report.publish_nightly_report(run, "o/r", "body\n")
    return calls


def test_an_open_issue_gets_a_comment_and_no_second_issue() -> None:
    calls = _publish("12\n")
    assert [c[:3] for c in calls[1:]] == [["issue", "comment", "12"]]


def test_without_an_open_issue_one_is_opened_with_the_label() -> None:
    calls = _publish("")
    create = next(c for c in calls if c[:2] == ["issue", "create"])
    labels = create[create.index("--label") + 1].split(",")
    assert labels[0] == "ci-nightly-red" and "phase:M5.7" in labels
    assert calls[-1][1:4] == ["-X", "POST", "repos/o/r/issues/19537/sub_issues"]
    assert calls[-1][-1] == "sub_issue_id=9001"


def test_the_sweeps_own_tracker_is_reused_and_labelled_instead_of_opening_a_second_issue() -> None:
    own = REPORT_MARKER.format(file=report.WORKFLOW_FILE) + "\nbody"
    other = REPORT_MARKER.format(file="other.yml")
    listing = "".join(json.dumps({"number": n, "body": b}) + "\n" for n, b in ((3, other), (9, own), (5, own)))
    calls = _publish("", listing)
    assert not any(c[:2] == ["issue", "create"] for c in calls)
    assert [c[:3] for c in calls[-2:]] == [["issue", "comment", "5"], ["issue", "edit", "5"]]
    assert calls[-1][-2:] == ["--add-label", "ci-nightly-red"]


def test_the_issue_names_its_parent_and_claims_no_block_that_does_not_exist_yet() -> None:
    body = report.nightly_issue_body("r")
    assert "Parent: #19537" in body and "will wait once dev-skills#349 lands" in body


def test_the_scheduled_failure_sweep_reads_the_issue_as_tracking_and_already_reported() -> None:
    body = report.nightly_issue_body(report.report_text("u", "42", "abc", ["j"], []))
    assert tracked_workflow_files(body) == {"scheduled-nightly-suite.yml"}
    assert marker_events({"body": body}, []) == [("run", "42")]


def test_a_long_failure_list_is_counted_not_dumped() -> None:
    tests = [f"a_test.py::t{i}" for i in range(report.MAX_LISTED + 5)]
    assert "- and 5 more" in report.report_text("u", "1", "abc", [], tests)
