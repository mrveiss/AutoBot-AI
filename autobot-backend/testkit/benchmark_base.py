# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Runner of the timing suites: warm-up, timed iterations, statistics, a report and a comparison with a baseline.

It lives in ``testkit`` because the suites are backend tests: ``tests`` is a package of the backend's own, so
``tests.benchmarks`` under the infrastructure tree could never be imported from here (#21680).

Issue #58 - Performance Benchmarking Suite
Author: mrveiss
"""

import inspect
import json
import statistics
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from autobot_shared.logging_manager import get_logger
from autobot_shared.perf_work_budget import assert_within_work_budget

logger = get_logger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TimingResult:
    """What one benchmark measured. Not ``api.benchmarks.BenchmarkResult``, which is a model's answer score."""

    name: str
    iterations: int
    total_time_ms: float
    avg_time_ms: float
    min_time_ms: float
    max_time_ms: float
    median_time_ms: float
    std_dev_ms: float
    p95_time_ms: float
    p99_time_ms: float
    ops_per_second: float
    timestamp: str = field(default_factory=_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)
    passed: bool = True
    error: str | None = None


@dataclass
class RegressionCheck:
    """Result of regression detection"""

    benchmark_name: str
    current_avg_ms: float
    baseline_avg_ms: float
    regression_percent: float
    is_regression: bool
    threshold_percent: float


class BenchmarkTimer:
    """Context manager for timing benchmark operations"""

    def __init__(self):
        self.start_time = None
        self.end_time = None
        self.elapsed_ms = 0.0

    def __enter__(self):
        self.start_time = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.end_time = time.perf_counter()
        self.elapsed_ms = (self.end_time - self.start_time) * 1000


async def _call(func: Callable) -> None:
    """Run *func*, and what it returns when that is awaitable: ``lambda: operation()`` is no coroutine function."""
    outcome = func()
    if inspect.isawaitable(outcome):
        await outcome


def _percentile(sorted_times: list[float], share: float) -> float:
    return sorted_times[min(int(len(sorted_times) * share), len(sorted_times) - 1)]


class BenchmarkRunner:
    """Core benchmark execution and analysis"""

    def __init__(
        self,
        warmup_iterations: int = 3,
        default_iterations: int = 10,
        regression_threshold_percent: float = 20.0,
    ):
        self.warmup_iterations = warmup_iterations
        self.default_iterations = default_iterations
        self.regression_threshold = regression_threshold_percent
        self.results: list[TimingResult] = []
        self.baselines: dict[str, TimingResult] = {}

    def run_benchmark(
        self,
        name: str,
        func: Callable,
        iterations: int | None = None,
        setup: Callable | None = None,
        teardown: Callable | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TimingResult:
        """Time ``func`` after the warm-up; the first exception ends the run and marks the result failed."""
        if setup:
            setup()
        for _ in range(self.warmup_iterations):
            try:
                func()
            except Exception:
                logger.debug("warm-up of %s failed", name, exc_info=True)
        times_ms: list[float] = []
        error = None
        for _ in range(self.default_iterations if iterations is None else iterations):
            with BenchmarkTimer() as timer:
                try:
                    func()
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                    break
            times_ms.append(timer.elapsed_ms)
        if teardown:
            teardown()
        return self._record(name, times_ms, error, metadata)

    async def run_async_benchmark(
        self,
        name: str,
        func: Callable,
        iterations: int | None = None,
        setup: Callable | None = None,
        teardown: Callable | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TimingResult:
        """``run_benchmark`` for callables that may return an awaitable."""
        if setup:
            await _call(setup)
        for _ in range(self.warmup_iterations):
            try:
                await _call(func)
            except Exception:
                logger.debug("warm-up of %s failed", name, exc_info=True)
        times_ms: list[float] = []
        error = None
        for _ in range(self.default_iterations if iterations is None else iterations):
            with BenchmarkTimer() as timer:
                try:
                    await _call(func)
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                    break
            times_ms.append(timer.elapsed_ms)
        if teardown:
            await _call(teardown)
        return self._record(name, times_ms, error, metadata)

    def _record(
        self, name: str, times_ms: list[float], error: str | None, metadata: dict[str, Any] | None
    ) -> TimingResult:
        """Keep and return the statistics of one run; no timed iteration gives zeros and a failed result."""
        if not times_ms and error is None:
            error = "no iteration was timed"
        times = sorted(times_ms) or [0.0]
        average = statistics.mean(times)
        result = TimingResult(
            name=name,
            iterations=len(times_ms),
            total_time_ms=sum(times),
            avg_time_ms=average,
            min_time_ms=times[0],
            max_time_ms=times[-1],
            median_time_ms=statistics.median(times),
            std_dev_ms=statistics.stdev(times) if len(times) > 1 else 0.0,
            p95_time_ms=_percentile(times, 0.95),
            p99_time_ms=_percentile(times, 0.99),
            ops_per_second=1000.0 / average if average > 0 else 0.0,
            metadata=metadata or {},
            passed=error is None,
            error=error,
        )
        self.results.append(result)
        return result

    def check_regression(self, result: TimingResult) -> RegressionCheck | None:
        """Check if benchmark result shows regression from baseline"""
        if result.name not in self.baselines:
            return None

        baseline = self.baselines[result.name]
        if baseline.avg_time_ms == 0:
            return None

        regression_percent = ((result.avg_time_ms - baseline.avg_time_ms) / baseline.avg_time_ms) * 100

        is_regression = regression_percent > self.regression_threshold

        return RegressionCheck(
            benchmark_name=result.name,
            current_avg_ms=result.avg_time_ms,
            baseline_avg_ms=baseline.avg_time_ms,
            regression_percent=regression_percent,
            is_regression=is_regression,
            threshold_percent=self.regression_threshold,
        )

    def set_baseline(self, name: str, result: TimingResult):
        """Set baseline for regression detection"""
        self.baselines[name] = result

    def save_results(self, filepath: Path):
        """Save benchmark results to JSON file"""
        data = {
            "timestamp": _now_iso(),
            "total_benchmarks": len(self.results),
            "passed": sum(1 for r in self.results if r.passed),
            "failed": sum(1 for r in self.results if not r.passed),
            "results": [asdict(r) for r in self.results],
        }

        filepath.parent.mkdir(parents=True, exist_ok=True)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def load_baselines(self, filepath: Path):
        """Load baselines from previous benchmark run"""
        if not filepath.exists():
            return

        with open(filepath, encoding="utf-8") as f:
            data = json.load(f)

        for result_data in data.get("results", []):
            result = TimingResult(**result_data)
            self.baselines[result.name] = result

    def generate_report(self) -> str:
        """A text report of every result, with the change against its baseline where there is one."""
        rule = "=" * 80
        passed = sum(1 for r in self.results if r.passed)
        lines = [rule, "PERFORMANCE BENCHMARK REPORT", f"Generated: {_now_iso()}", rule, ""]
        lines += [f"Total Benchmarks: {len(self.results)}", f"Passed: {passed}"]
        lines += [f"Failed: {len(self.results) - passed}", ""]
        for result in self.results:
            lines += ["-" * 80, *self._result_lines(result), ""]
        return "\n".join([*lines, rule])

    def _result_lines(self, result: TimingResult) -> list[str]:
        lines = [f"Benchmark: {result.name}", f"  Status: {'PASS' if result.passed else 'FAIL'}"]
        if result.error:
            return [*lines, f"  Error: {result.error}"]
        lines.append(f"  Iterations: {result.iterations}")
        figures = {
            "Avg Time": result.avg_time_ms,
            "Min Time": result.min_time_ms,
            "Max Time": result.max_time_ms,
            "Median": result.median_time_ms,
            "Std Dev": result.std_dev_ms,
            "P95": result.p95_time_ms,
            "P99": result.p99_time_ms,
        }
        lines += [f"  {label}: {value:.2f} ms" for label, value in figures.items()]
        lines.append(f"  Ops/sec: {result.ops_per_second:.2f}")
        regression = self.check_regression(result)
        if regression:
            lines.append(f"  Regression Check: {'REGRESSION' if regression.is_regression else 'OK'}")
            lines.append(f"    Baseline: {regression.baseline_avg_ms:.2f} ms")
            lines.append(f"    Change: {regression.regression_percent:+.1f}%")
        return lines


# Pytest fixtures and markers for benchmark tests
@pytest.fixture
def benchmark_runner():
    """Pytest fixture providing benchmark runner instance"""
    return BenchmarkRunner()


def benchmark_test(func):
    """Put a single function into the ``performance`` selection, for a module that is not all benchmarks."""
    return pytest.mark.performance(func)


def assert_performance(result: TimingResult, budget_units: float, calibrated_under: str | None = None) -> None:
    """The average of ``result`` stays within a budget of work units, never of milliseconds (#15055)."""
    assert_within_work_budget(result.avg_time_ms, budget_units, result.name, calibrated_under)
