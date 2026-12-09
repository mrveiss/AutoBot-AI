# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Free pool slots: capacity minus busy jobs; 0 when the pool looks offline or on any API error (#22912, #22945)."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline-scripts"))
import ci_heavy_slots as slots  # noqa: E402
from ci_dispatch_watchdog import DEFAULT_JOB_OVERDUE_MINUTES  # noqa: E402
from github_api import WatchdogApiError  # noqa: E402

HEAVY = ["self-hosted", "autobot-heavy"]


class FakeApi:
    def __init__(self, runs: dict[str, list[int]], jobs: dict[int, list[dict[str, Any]]], fail: bool = False):
        self.runs, self.jobs, self.fail = runs, jobs, fail

    def recent_runs(self, per_page: int = 100, run_status: str = "") -> list[dict[str, Any]]:
        if self.fail:
            raise WatchdogApiError("boom", 500)
        return [{"id": rid} for rid in self.runs.get(run_status, [])]

    def run_jobs(self, run_id: int) -> list[dict[str, Any]]:
        return self.jobs[run_id]


def _job(status: str, labels: list[str]) -> dict[str, Any]:
    return {"status": status, "labels": labels}


@pytest.mark.parametrize(
    ("jobs", "capacity", "expected"),
    [
        ([], 2, 2),
        ([_job("in_progress", HEAVY)], 2, 1),
        ([_job("in_progress", HEAVY), _job("queued", HEAVY)], 2, 0),
        ([_job("in_progress", HEAVY)] * 5, 2, 0),
        ([_job("in_progress", ["ubuntu-latest"]), _job("queued", ["self-hosted", "other"])], 2, 2),
        ([_job("completed", HEAVY)], 2, 2),
        ([], 20, 8),
    ],
)
def test_slots_are_capacity_minus_busy_clamped(jobs: list, capacity: int, expected: int) -> None:
    api = FakeApi({"in_progress": [1]}, {1: jobs})
    assert slots.compute_slots(api, capacity) == expected  # type: ignore[arg-type]


def test_busy_counts_queued_and_running_runs() -> None:
    api = FakeApi({"in_progress": [1], "queued": [2]}, {1: [_job("in_progress", HEAVY)], 2: [_job("queued", HEAVY)]})
    assert slots.compute_slots(api, 3) == 1  # type: ignore[arg-type]


def test_api_error_falls_back_to_zero_slots() -> None:
    assert slots.compute_slots(FakeApi({}, {}, fail=True), 2) == 0  # type: ignore[arg-type]
    assert slots.compute_slots(None, 2) == 0


@pytest.mark.parametrize(("raw", "expected"), [(None, 2), ("", 2), ("3", 3), ("0", 0), ("x", 2), ("-1", 2)])
def test_capacity_defaults_to_two(raw: str | None, expected: int) -> None:
    assert slots.parse_capacity(raw) == expected


def _aged(status: str, minutes: int, labels: list[str] = HEAVY) -> dict[str, Any]:
    created = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    stamp = created.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"status": status, "labels": labels, "created_at": stamp, "started_at": stamp}


STALE = slots.DEFAULT_STALE_QUEUE_MINUTES + 5


def test_a_stale_queued_heavy_job_with_none_running_means_offline() -> None:
    api = FakeApi({"queued": [1]}, {1: [_aged("queued", STALE)]})
    assert slots.compute_slots(api, 2) == 0  # type: ignore[arg-type]


def test_a_running_heavy_job_means_the_pool_is_alive() -> None:
    api = FakeApi({"queued": [1], "in_progress": [2]}, {1: [_aged("queued", STALE)], 2: [_aged("in_progress", 3)]})
    assert slots.compute_slots(api, 3) == 1  # type: ignore[arg-type]


def test_a_wedged_running_job_is_not_evidence_of_life() -> None:
    wedged = _aged("in_progress", DEFAULT_JOB_OVERDUE_MINUTES + 5)
    api = FakeApi({"queued": [1], "in_progress": [2]}, {1: [_aged("queued", STALE)], 2: [wedged]})
    assert slots.compute_slots(api, 3) == 0  # type: ignore[arg-type]


def test_a_bad_stale_queue_value_routes_hosted_instead_of_failing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(slots.STALE_QUEUE_ENV, "soon")
    api = FakeApi({"queued": [1]}, {1: [_aged("queued", 1)]})
    assert slots.compute_slots(api, 2) == 0  # type: ignore[arg-type]


def test_a_fresh_queue_gives_the_normal_slots() -> None:
    api = FakeApi({"queued": [1]}, {1: [_aged("queued", 1)]})
    assert slots.compute_slots(api, 2) == 1  # type: ignore[arg-type]


def test_a_stale_queue_of_another_pool_is_not_this_pools_outage() -> None:
    api = FakeApi({"queued": [1]}, {1: [_aged("queued", STALE, ["self-hosted", "other"])]})
    assert slots.compute_slots(api, 2) == 2  # type: ignore[arg-type]
