# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The known-uncancellable run list and how the watchdog treats it (#23480).

Six zero-job ghost runs cannot be cancelled by anyone but GitHub Support. A listed run is reported and not
failed; an unlisted superseded run still fails; a listed run that is gone, finished or unverifiable fails
naming the entry to delete.
"""

import ast
import importlib.util
from datetime import datetime, timedelta, timezone

import pytest
from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache

WATCHDOG_PATH = repo_root() / "pipeline-scripts" / "ci_dispatch_watchdog.py"
KNOWN_PATH = repo_root() / "pipeline-scripts" / "ci_known_uncancellable_runs.py"
REPO = "mrveiss/AutoBot-AI"
ISSUE = 23480
CONFIG = {"stall_minutes": 45, "max_job_lookups": 5, "job_overdue_minutes": 45}


@pytest.fixture(scope="module")
def watchdog():
    spec = importlib.util.spec_from_file_location("ci_dispatch_watchdog", WATCHDOG_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _member(run_number, minutes_ago):
    return {
        "id": 5000 + run_number,
        "run_number": run_number,
        "name": "Frontend Testing Suite",
        "workflow_id": 77,
        "head_branch": "main",
        "event": "push",
        "status": "queued",
        "created_at": _ago(minutes_ago),
        "head_repository": {"full_name": REPO},
        "html_url": f"https://example.invalid/runs/{5000 + run_number}",
    }


def _api(watchdog, fetch):
    """A fake API: the queue holds a stuck predecessor (id 5001) and the newest run (id 5002)."""

    class _Api:
        repository = REPO

        def recent_runs(self, per_page=100, run_status=""):
            return [_member(1, 20), _member(2, 1)] if run_status == "queued" else []

        def run_jobs(self, run_id):
            return []

        def get_run(self, run_id):
            return fetch(run_id)

    return _Api()


def _config(known):
    return {**CONFIG, "known_uncancellable_runs": known}


def _still_queued(run_id):
    return {"id": run_id, "status": "queued"}


def test_a_listed_superseded_run_is_reported_and_does_not_fail(watchdog, capsys):
    api = _api(watchdog, _still_queued)

    verdict = watchdog.check_runner_starvation(api, _config({5001: ISSUE}))

    out = capsys.readouterr().out
    assert verdict == 0, out
    assert f"known uncancellable, reported (#{ISSUE}):" in out
    assert "https://example.invalid/runs/5001" in out
    assert "::error::" not in out
    assert "Supersession scan: 0 stuck predecessor(s)" in out
    assert "1 more skipped as known-uncancellable" in out


def test_an_unlisted_superseded_run_still_fails(watchdog, capsys):
    api = _api(watchdog, _still_queued)

    verdict = watchdog.check_runner_starvation(api, _config({9999: ISSUE}))

    out = capsys.readouterr().out
    assert verdict == 1, out
    assert "1 workflow run(s) are superseded predecessors" in out
    assert "known uncancellable, reported" not in out


def test_a_listed_run_that_is_gone_fails_naming_the_entry(watchdog, capsys):
    def gone(run_id):
        raise watchdog.WatchdogApiError("not found", 404)

    verdict = watchdog.check_runner_starvation(_api(watchdog, gone), _config({5001: ISSUE}))

    out = capsys.readouterr().out
    assert verdict == 1, out
    assert f"::error::KNOWN_UNCANCELLABLE_RUNS entry 5001 (#{ISSUE}) is stale" in out
    assert "HTTP 404" in out


def test_a_listed_run_that_completed_fails_naming_the_entry(watchdog, capsys):
    done = lambda run_id: {"id": run_id, "status": "completed"}  # noqa: E731

    verdict = watchdog.check_runner_starvation(_api(watchdog, done), _config({5001: ISSUE}))

    out = capsys.readouterr().out
    assert verdict == 1, out
    assert "entry 5001" in out
    assert "'completed'" in out


def test_a_fetch_error_other_than_404_fails_as_unknown(watchdog, capsys):
    def refused(run_id):
        raise watchdog.WatchdogApiError("server error", 500)

    verdict = watchdog.check_runner_starvation(_api(watchdog, refused), _config({5001: ISSUE}))

    out = capsys.readouterr().out
    assert verdict == 1, out
    assert "UNKNOWN" in out
    assert "entry 5001" in out


def test_a_fresh_entry_whose_run_was_not_in_the_scan_is_still_verified(watchdog, capsys):
    """Every entry is fetched, not only those the scan happened to see."""
    seen = []

    def record(run_id):
        seen.append(run_id)
        return _still_queued(run_id)

    watchdog.check_runner_starvation(_api(watchdog, record), _config({7777: ISSUE}))

    assert seen == [7777]
    assert "Known-uncancellable list: 1 entr(ies) checked" in capsys.readouterr().out


def _known_literal():
    tree = parse_cache.parse(KNOWN_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "KNOWN_UNCANCELLABLE_RUNS":
            return node.value
    raise AssertionError("KNOWN_UNCANCELLABLE_RUNS is not defined")


def test_the_list_maps_unique_int_run_ids_to_int_issue_numbers():
    literal = _known_literal()
    keys = [k.value for k in literal.keys]
    values = [v.value for v in literal.values]

    assert keys and all(type(k) is int for k in keys)
    assert len(keys) == len(set(keys)), "a run id is listed twice"
    assert all(type(v) is int and v > 0 for v in values)
    assert ISSUE in values


def test_the_production_config_carries_the_list(watchdog, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)

    config = watchdog.load_config()

    assert config["known_uncancellable_runs"] is watchdog.KNOWN_UNCANCELLABLE_RUNS
    assert set(config["known_uncancellable_runs"]) >= {47899930009, 47900100592}
