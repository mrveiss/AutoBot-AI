# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The CodeQL gate compares a dispatched run's alerts with the default branch's (#20825).

A pull request used to be analysed under `refs/pull/<n>/merge`, where GitHub compared it with its base. A
dispatched run is analysed under `refs/heads/<branch>`, so check_codeql_alert_ceiling.sh makes the comparison
itself. Driven with the fake `gh` of codeql_alert_ceiling_is_wired_15333_test.py, which answers the default
branch's alerts apart from the head ref's.
"""

from __future__ import annotations

from repo_tests.codeql_alert_ceiling_is_wired_15333_test import (
    _CHECKS_WITHOUT_CODEQL,
    _CODEQL_AT_SHA,
    _gate,
)

_ONE = '[{"number":7}]'
_TWO = '[{"number":7},{"number":9}]'


def test_an_alert_open_on_the_head_and_not_on_the_default_branch_fails(tmp_path):
    """SHOULD trip: alert 9 is new, even though the absolute count would sit at the ceiling."""
    result = _gate(tmp_path, analyses=_CODEQL_AT_SHA, alerts=_TWO, alerts_main=_ONE)
    assert result.returncode == 1
    assert "not on refs/heads/main: 9" in result.stderr


def test_no_new_alert_passes_the_comparison_and_the_gate(tmp_path):
    """SHOULD NOT trip: nothing open on either ref (the ceiling is 0)."""
    result = _gate(tmp_path, analyses=_CODEQL_AT_SHA, alerts="[]", alerts_main="[]")
    assert result.returncode == 0, result.stderr
    assert "no alert on refs/pull/1/merge is new against refs/heads/main" in result.stdout


def test_a_head_that_fixed_an_alert_is_not_new(tmp_path):
    result = _gate(tmp_path, analyses=_CODEQL_AT_SHA, alerts="[]", alerts_main=_ONE)
    assert result.returncode == 0, result.stderr
    assert "is new against" in result.stdout


def test_an_errored_default_branch_read_fails_closed(tmp_path):
    result = _gate(tmp_path, analyses=_CODEQL_AT_SHA, alerts=_ONE, alerts_main="not json")
    assert result.returncode == 1
    assert "refs/heads/main" in result.stderr


def test_a_docs_only_change_skips_the_comparison_and_neither_hangs_nor_fails(tmp_path):
    """CodeQL never ran (no analysis, no check): the default-branch count stands, with no comparison and no wait."""
    result = _gate(
        tmp_path,
        analyses="[]",
        alerts="[]",
        alerts_unscoped="[]",
        alerts_main=_ONE,
        checks=_CHECKS_WITHOUT_CODEQL,
        wait_s=0,
    )
    assert result.returncode == 0, result.stderr
    assert "is new against" not in result.stdout
    assert "CodeQL did not run for this ref" in result.stdout


# #22842: CodeQL uploads one analysis per category, at different times. The first upload must not end the wait.
_CODEQL_ACTIONS = '{"tool":{"name":"CodeQL"},"commit_sha":"cafe1234","category":"/language:actions"}'
_CODEQL_PYTHON = '{"tool":{"name":"CodeQL"},"commit_sha":"cafe1234","category":"/language:python"}'
_RUNNING = '{"total_count":1,"check_runs":[{"name":"Analyze (python)","status":"in_progress"}]}'
_DONE = '{"total_count":1,"check_runs":[{"name":"Analyze (python)","status":"completed"}]}'


def test_the_first_category_upload_does_not_end_the_wait_and_the_analyses_are_re_read(tmp_path):
    """One analysis (actions) exists while the python Analyze check is pending: the gate waits, then re-reads."""
    result = _gate(
        tmp_path,
        analyses="",
        alerts=_TWO,
        alerts_main=_ONE,
        analyses_seq=[f"[{_CODEQL_ACTIONS}]", f"[{_CODEQL_ACTIONS}]", f"[{_CODEQL_ACTIONS},{_CODEQL_PYTHON}]"],
        checks_seq=[_RUNNING, _DONE],
        wait_s=60,
    )
    assert "CodeQL still running for cafe1234" in result.stdout, result.stdout
    assert (tmp_path / "analyses.n").read_text(encoding="utf-8").strip() == "3", "read, read after the poll, re-read"
    assert result.returncode == 1 and "not on refs/heads/main: 9" in result.stderr


def test_an_analysis_with_nothing_pending_is_counted_without_waiting(tmp_path):
    result = _gate(tmp_path, analyses=f"[{_CODEQL_ACTIONS}]", alerts="[]", alerts_main="[]", checks=_DONE, wait_s=60)
    assert result.returncode == 0, result.stderr
    assert "still running" not in result.stdout


def test_a_category_that_finishes_before_the_first_pending_check_is_still_read(tmp_path):
    """The first read sees only actions; python finishes before the pending call. The re-read must see both."""
    result = _gate(
        tmp_path,
        analyses="",
        alerts="[]",
        alerts_main="[]",
        analyses_seq=[f"[{_CODEQL_ACTIONS}]", f"[{_CODEQL_ACTIONS},{_CODEQL_PYTHON}]"],
        checks=_DONE,
        wait_s=60,
    )
    assert result.returncode == 0, result.stderr
    assert "still running" not in result.stdout
    # The fake's counter stops at the sequence length, so "2" proves the second answer was served.
    assert (tmp_path / "analyses.n").read_text(encoding="utf-8").strip() == "2", "the count is taken after the re-read"
