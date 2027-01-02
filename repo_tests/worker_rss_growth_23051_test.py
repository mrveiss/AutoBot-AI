# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-module worker RSS growth is recorded and reported on every python-suite shard (#23051)."""

from __future__ import annotations

import json
import re
import sys
import warnings
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests.worker_rss_growth import GrowthTracker, module_of_nodeid

_ROOT = repo_root()
sys.path.insert(0, str(_ROOT / "scripts" / "ci"))
import rss_growth_report as report  # noqa: E402


def _tracker(*readings: tuple[int, int] | None, worker: str = "gw0", directory: Path | None = None) -> GrowthTracker:
    queue = list(readings)
    return GrowthTracker(worker, meter=lambda: queue.pop(0), directory=directory)


def test_a_module_record_is_the_growth_between_its_first_test_and_its_last() -> None:
    tracker = _tracker((1000, 1000), (1600, 1700), (1600, 1700), (1900, 2000))
    for node in ("a_test.py::t1", "a_test.py::t2", "b_test.py::t1"):
        tracker.test_started(node)
    tracker.finish()
    first, second = tracker.records
    assert (first.module, first.delta_kb, first.tests, first.peak_kb) == ("a_test.py", 600, 2, 1700)
    assert (second.module, second.delta_kb, second.tests) == ("b_test.py", 300, 1)


def test_an_unreadable_meter_is_a_null_record_never_zero_growth() -> None:
    tracker = _tracker(None, None)
    tracker.test_started("a_test.py::t1")
    tracker.finish()
    (record,) = tracker.records
    assert record.delta_kb is None and record.start_kb is None


def test_finish_with_no_test_started_records_nothing() -> None:
    tracker = _tracker()
    tracker.finish()
    assert tracker.records == []


def test_module_of_takes_everything_before_the_first_separator() -> None:
    assert module_of_nodeid("pkg/a_test.py::Cls::test_x[1::2]") == "pkg/a_test.py"


def test_the_written_records_are_what_the_report_reads_biggest_grower_first(tmp_path: Path) -> None:
    low = _tracker((0, 0), (100, 100), directory=tmp_path)
    high = _tracker((0, 0), (9000, 9500), worker="gw1", directory=tmp_path)
    low.test_started("small_test.py::t")
    low.finish()
    high.test_started("big_test.py::t")
    high.finish()
    text = report.render(report.load_growth_records(tmp_path), top=1, label="shard 3")
    assert "| 1 | big_test.py | gw1 |" in text and "small_test.py" not in text
    assert "highest worker peak" in text and "shard 3" in text


def test_a_modules_intervals_on_one_worker_are_summed_before_ranking(tmp_path: Path) -> None:
    mib = [(n * 1024, n * 1024) for n in (0, 6, 6, 16, 16, 22)]
    tracker = _tracker(*mib, directory=tmp_path)
    for node in ("a.py::Class1::t", "b.py::t", "a.py::Class2::t"):
        tracker.test_started(node)
    tracker.finish()
    text = report.render(report.load_growth_records(tmp_path), top=2, label="x")
    assert "| 1 | a.py | gw0 | 12 | 22 | 2 |" in text and "| 2 | b.py | gw0 | 10 |" in text


def test_the_same_module_on_two_workers_is_not_summed(tmp_path: Path) -> None:
    for worker, module, grown in (("gw0", "a.py", 6), ("gw1", "a.py", 6), ("gw2", "b.py", 10)):
        tracker = _tracker((0, 0), (grown * 1024, grown * 1024), worker=worker, directory=tmp_path)
        tracker.test_started(f"{module}::t")
        tracker.finish()
    text = report.render(report.load_growth_records(tmp_path), top=1, label="x")
    assert "| 1 | b.py | gw2 | 10 |" in text


def test_a_closed_module_is_on_disk_before_the_session_ends(tmp_path: Path) -> None:
    tracker = _tracker((0, 0), (100, 100), (100, 100), directory=tmp_path)
    tracker.test_started("a_test.py::t")
    tracker.test_started("b_test.py::t")
    assert [r["module"] for r in report.load_growth_records(tmp_path)] == [
        "a_test.py"
    ], "a worker killed here keeps this line"


def test_the_report_names_unmeasured_records_instead_of_ranking_them(tmp_path: Path) -> None:
    (tmp_path / "rss-gw0.jsonl").write_text(
        json.dumps(
            {
                "module": "m.py",
                "worker": "gw0",
                "start_kb": None,
                "end_kb": None,
                "peak_kb": None,
                "tests": 1,
                "delta_kb": None,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    text = report.render(report.load_growth_records(tmp_path), top=20, label="x")
    assert "0 module records measured, 1 with an unreadable meter" in text and "| 1 |" not in text


def test_an_empty_directory_is_named_as_unrecorded_never_as_an_empty_ranking(tmp_path: Path, capsys) -> None:
    with pytest.raises(FileNotFoundError):
        report.load_growth_records(tmp_path)
    assert report.main([str(tmp_path)]) == 0
    out = capsys.readouterr()
    assert "No worker memory growth records" in out.out and "::warning title=rss growth report::" in out.err


def test_an_unwritable_folder_warns_once_and_the_run_goes_on(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("", encoding="utf-8")
    tracker = _tracker((0, 0), (100, 100), (100, 100), (200, 200), directory=blocker)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        tracker.test_started("a_test.py::t")
        tracker.test_started("b_test.py::t")
        tracker.finish()
    assert [str(w.message).startswith("worker memory growth is not being recorded") for w in caught] == [True]
    assert [r.module for r in tracker.records] == ["a_test.py", "b_test.py"]


def test_a_cut_off_line_is_skipped_and_counted_in_the_report(tmp_path: Path, capsys) -> None:
    tracker = _tracker((0, 0), (9000, 9500), directory=tmp_path)
    tracker.test_started("a_test.py::t")
    tracker.finish()
    with open(tmp_path / "rss-gw0.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"module": "cut_of')
    assert report.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "| 1 | a_test.py |" in out and "1 lines did not parse and were skipped." in out


def test_every_python_suite_shard_loads_the_plugin_and_publishes_the_report() -> None:
    text = (_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    invocations = re.findall(r"-p repo_tests\.stable_shard -p repo_tests\.inflight_test_watch([^\n]*)", text)
    assert len(invocations) == 2, "backend and SLM sessions"
    assert all("-p repo_tests.worker_rss_growth" in tail for tail in invocations)
    shard = yaml.safe_load(text)["jobs"]["python-shard"]["steps"]
    reports = [s for s in shard if "rss_growth_report.py" in str(s.get("run", ""))]
    assert len(reports) == 1 and reports[0]["if"] == "${{ !cancelled() }}"
    uploads = [s for s in shard if str(s.get("with", {}).get("name", "")).startswith("python-suite-rss-")]
    assert len(uploads) == 1 and uploads[0]["if"] == "${{ !cancelled() }}"
