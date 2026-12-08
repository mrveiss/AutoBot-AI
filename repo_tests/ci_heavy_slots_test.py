# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Free pool slots: min(capacity, online runners) minus busy jobs, 0 on any API error (#22912, #22945)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline-scripts"))
import ci_heavy_slots as slots  # noqa: E402
from github_api import WatchdogApiError  # noqa: E402

HEAVY = ["self-hosted", "autobot-heavy"]


class FakeApi:
    def __init__(
        self,
        runs: dict[str, list[int]],
        jobs: dict[int, list[dict[str, Any]]],
        fail: bool = False,
        runners: list[dict[str, Any]] | None = None,
        runners_fail: bool = False,
    ):
        self.runs, self.jobs, self.fail = runs, jobs, fail
        self.runners = runners if runners is not None else [_runner("online")] * slots.MATRIX_SIZE
        self.runners_fail = runners_fail

    def repo_runners(self) -> list[dict[str, Any]]:
        if self.runners_fail:
            raise WatchdogApiError("forbidden", 403)
        return self.runners

    def recent_runs(self, per_page: int = 100, run_status: str = "") -> list[dict[str, Any]]:
        if self.fail:
            raise WatchdogApiError("boom", 500)
        return [{"id": rid} for rid in self.runs.get(run_status, [])]

    def run_jobs(self, run_id: int) -> list[dict[str, Any]]:
        return self.jobs[run_id]


def _runner(status: str, labels: tuple[str, ...] = ("self-hosted", "autobot-heavy")) -> dict[str, Any]:
    return {"status": status, "labels": [{"name": name} for name in labels]}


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


def test_offline_runners_give_zero_slots() -> None:
    api = FakeApi({}, {}, runners=[_runner("offline"), _runner("offline")])
    assert slots.compute_slots(api, 2) == 0  # type: ignore[arg-type]
    assert slots.compute_slots(FakeApi({}, {}, runners=[]), 2) == 0  # type: ignore[arg-type]


def test_one_online_runner_caps_the_slots_at_one() -> None:
    api = FakeApi({}, {}, runners=[_runner("online"), _runner("offline")])
    assert slots.compute_slots(api, 2) == 1  # type: ignore[arg-type]


def test_busy_jobs_are_subtracted_from_the_online_cap() -> None:
    api = FakeApi({"in_progress": [1]}, {1: [_job("in_progress", HEAVY)]}, runners=[_runner("online")])
    assert slots.compute_slots(api, 2) == 0  # type: ignore[arg-type]


def test_only_pool_labelled_online_runners_count() -> None:
    other = _runner("online", ("self-hosted", "other"))
    assert slots.compute_slots(FakeApi({}, {}, runners=[other]), 2) == 0  # type: ignore[arg-type]
    assert slots.compute_slots(FakeApi({}, {}, runners=[other, _runner("online")]), 2) == 1  # type: ignore[arg-type]


def test_a_runner_list_error_gives_zero_slots() -> None:
    assert slots.compute_slots(FakeApi({}, {}, runners_fail=True), 2) == 0  # type: ignore[arg-type]
