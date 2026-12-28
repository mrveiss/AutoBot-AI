# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The benchmark runner counts what it ran, reports a failure and compares with a baseline (#21680)."""

from dataclasses import replace

import pytest

from testkit.benchmark_base import BenchmarkRunner, assert_performance


def _boom() -> None:
    raise ValueError("no such document")


def test_warm_up_runs_are_not_counted():
    calls: list[int] = []
    result = BenchmarkRunner(warmup_iterations=2).run_benchmark("op", lambda: calls.append(1), iterations=5)
    assert (len(calls), result.iterations, result.passed) == (7, 5, True)
    assert result.min_time_ms <= result.median_time_ms <= result.p95_time_ms <= result.max_time_ms


@pytest.mark.asyncio
async def test_a_coroutine_function_is_awaited():
    calls: list[int] = []

    async def operation() -> None:
        calls.append(1)

    result = await BenchmarkRunner(warmup_iterations=1).run_async_benchmark("op", operation, iterations=3)
    assert (len(calls), result.iterations) == (4, 3)


@pytest.mark.asyncio
async def test_a_coroutine_from_a_plain_function_is_awaited_too():
    async def operation() -> None:
        _boom()

    result = await BenchmarkRunner(warmup_iterations=0).run_async_benchmark("op", lambda: operation(), iterations=3)
    assert (result.passed, result.error) == (False, "no such document")


@pytest.mark.parametrize("iterations", [0, -1])
def test_a_run_without_an_iteration_does_not_pass(iterations):
    result = BenchmarkRunner(warmup_iterations=0).run_benchmark("op", lambda: None, iterations=iterations)
    assert (result.passed, result.error, result.iterations) == (False, "no iteration was timed", 0)


def test_a_failure_is_in_the_result_and_in_the_report():
    runner = BenchmarkRunner()
    result = runner.run_benchmark("op", _boom)
    assert (result.passed, result.error, result.iterations) == (False, "no such document", 0)
    report = runner.generate_report()
    assert "Failed: 1" in report and "Error: no such document" in report


def test_a_run_that_measured_nothing_fails_its_budget():
    result = BenchmarkRunner().run_benchmark("op", _boom)
    with pytest.raises(AssertionError, match="did not run"):
        assert_performance(result, budget_units=1.0)


def test_a_slower_average_than_the_baseline_is_a_regression(tmp_path):
    runner = BenchmarkRunner(regression_threshold_percent=20.0)
    measured = replace(runner.run_benchmark("op", lambda: None), avg_time_ms=10.0)
    runner.results = [measured]
    runner.save_results(tmp_path / "baseline.json")
    runner.load_baselines(tmp_path / "baseline.json")
    assert runner.check_regression(replace(measured, avg_time_ms=12.5)).is_regression
    assert not runner.check_regression(replace(measured, avg_time_ms=11.0)).is_regression
    assert runner.check_regression(replace(measured, name="unknown")) is None
