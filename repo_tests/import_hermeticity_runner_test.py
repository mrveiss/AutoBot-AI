# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The sweep's bounded parallel probe runner (#23614), with stand-in probes so every shard can run it."""

import threading

from repo_tests import _import_hermeticity_scope as scope

_ENTRIES = [scope.Entry(".", f"autobot_shared.m{n}", f"autobot_shared/m{n}.py") for n in range(12)]


def test_probes_run_side_by_side_within_the_bound_and_keep_population_order() -> None:
    together = threading.Barrier(2, timeout=30)  # breaks, and fails the test, if only one probe runs at a time
    lock, running, peak = threading.Lock(), [0], [0]

    def probe(entry: scope.Entry) -> tuple[bool, str]:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        together.wait()
        with lock:
            running[0] -= 1
        return False, entry.module

    results, _ = scope.probe_all("probe", _ENTRIES, probe, population=len(_ENTRIES), workers=2)
    assert results == [(False, entry.module) for entry in _ENTRIES]
    assert peak[0] == 2


def test_the_summary_reports_population_count_percentiles_and_the_ten_slowest() -> None:
    _, summary = scope.probe_all("probe", _ENTRIES, lambda _: (True, ""), population=40, workers=2)
    assert "probe probes: population 40, probed 12, workers 2" in summary
    assert all(word in summary for word in ("count 12,", "p50 ", "p95 ", "max ", "slowest 10:"))
    assert sum(line.startswith("  ") for line in summary.splitlines()) == 10


def test_an_empty_selection_reports_no_timings() -> None:
    results, summary = scope.probe_all("probe", [], lambda _: (True, ""), population=3, workers=2)
    assert results == []
    assert "population 3, probed 0" in summary and "p50" not in summary
