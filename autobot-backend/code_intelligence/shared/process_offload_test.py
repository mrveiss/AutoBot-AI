# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A whole-tree scan must not stall the event loop (#12866).

``asyncio.to_thread`` moves work off the loop but not off the GIL, and
``analyze_directory`` is pure-Python `re`/`ast` — neither releases it. With
``uvicorn --workers 1`` there is no second worker, so every client stalls
together: 27.5% of the GUI's 5 s status polls exceeded their budget on a healthy
box and rendered "Backend API — Unreachable".

The load-bearing test is ``test_a_scan_in_a_process_does_not_delay_the_event_loop``.
It measures how long a 5 ms heartbeat actually takes while a GIL-bound scan runs,
both ways, and compares them.

Tick *count* was tried first and does not discriminate: CPython hands the GIL
over every switch interval, so the loop keeps running under ``to_thread`` — it
just runs late. Latency does discriminate, and reproducibly:

    asyncio.to_thread    median tick 10.7ms   p95 11.3-15.9ms
    ProcessPoolExecutor  median tick  5.3ms   p95  5.5ms

against a 5 ms request. That per-wakeup tax, compounded across every await in a
request, is how a 25 ms endpoint became a 12 s one. Everything else here is a
property of the plumbing — this is the property the issue is about.

HOW THE TAX IS MEASURED (#15221). Both numbers above were once also checked
against a wall-clock ceiling — ``in_process < 0.005 * 1.5``. A 7.5 ms ceiling on
a 5 ms heartbeat leaves 1.5x headroom on a machine that is also the CI runner,
and it failed at 50.6 ms on a PR whose entire diff was two session-ownership test
files. Its own message read "something is still contending for this process",
which on a shared runner is both the regression it guards and the ordinary
weather: the two are indistinguishable through an absolute clock.

The replacement is the heartbeat's delay against ITS OWN idle baseline — the
same 5 ms sleep, on the same loop, in windows either side of the scan. #15207's
CPU work unit does not transfer here: timed during the scan it is starved by the
very contention under test and the signal cancels, and timed outside it swung
1.43-3.27 ms across six samples on this host, a wider spread than the 2x signal.
The idle baseline held to within 1.4% over the same samples. See
``assert_within_baseline_ratio``.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import MagicMock

import pytest

from autobot_shared.perf_work_budget import (
    MeasurementStarved,
    assert_within_baseline_ratio,
    measure_with_starvation_retry,
    recording_work_units,
)
from code_intelligence.shared import process_offload
from code_intelligence.shared.process_offload import (
    run_directory_scan,
    run_isolated,
    shutdown_scan_pool,
)

pytestmark = pytest.mark.asyncio


class _FakeAnalyzer:
    """Stands in for a BaseCodeAnalyzer subclass.

    Module-level (not nested in a test) because a spawned child re-imports this
    module to unpickle the class — a locally defined one is unpicklable.
    """

    def __init__(self, project_root=None, exclude_patterns=None, use_semantic_analysis=False):
        self.project_root = Path(project_root) if project_root else Path.cwd()
        self.exclude_patterns = list(exclude_patterns or [])
        self.use_semantic_analysis = use_semantic_analysis
        self.results = []
        self.total_files_scanned = 0

    def analyze_directory(self, directory=None):
        self.results = [f"finding:{self.project_root.name}", f"dir:{directory}"]
        self.total_files_scanned = 7
        return self.results

    def get_summary(self):
        return {"total": len(self.results), "files_analyzed": self.total_files_scanned}


class _BurnCPU:
    """A deliberately GIL-bound workload, for the responsiveness test."""

    def __init__(self, project_root=None, exclude_patterns=None, use_semantic_analysis=False):
        self.project_root = Path(project_root) if project_root else Path.cwd()
        self.exclude_patterns = list(exclude_patterns or [])
        self.results = []
        self.total_files_scanned = 0

    def analyze_directory(self, directory=None):
        # Pure-Python arithmetic: holds the GIL exactly like a regex scan does.
        total = 0
        for i in range(4_000_000):
            total += i * i
        self.results = [total]
        self.total_files_scanned = 1
        return self.results


class _Boom:
    def __init__(self, **_kwargs):
        pass

    def analyze_directory(self, directory=None):
        raise RuntimeError("scan exploded in the child")


#: The heartbeat's requested interval. CPython's default GIL switch interval is
#: also 5 ms, and that is the tax the in-thread path adds to each wakeup.
_HEARTBEAT_SECONDS = 0.005

#: Quiet loop either side of the scan, whose ticks form the baseline. Two windows
#: rather than one because they BRACKET the measurement in time: a slow drift in
#: runner load then lands on baseline and measurement alike instead of on one.
_IDLE_BASELINE_WINDOW_SECONDS = 0.3

#: Fewest ticks a window may contribute before its median describes anything.
_MIN_TICKS_PER_WINDOW = 10

#: Bounded retries for a window that starved (#15266): fewer than
#: _MIN_TICKS_PER_WINDOW ticks says the runner was too busy to take THIS
#: measurement, not that the code regressed. Small and FIXED, never widened —
#: see ``measure_with_starvation_retry`` for why a starved window is retried
#: while a measured-and-failed ratio never is.
_MAX_STARVATION_RETRIES = 3

#: How far the heartbeat may drift above its own idle baseline while a scan runs
#: in another process. Measured over three runs on the #15221 host: 1.009, 1.016
#: and 1.023 offloaded, against 2.006, 2.015 and 2.024 with the scan forced
#: in-thread. 1.5 clears the highest offloaded reading by 47% and still fails the
#: in-thread regression by a third. Ratchet DOWN as runs report lower — never up.
_TICK_BUDGET_VS_IDLE = 1.5


@pytest.fixture(autouse=True)
def _record_perf(record_property):
    """#15055: send the measurement to the junit XML, green runs included."""
    with recording_work_units(record_property):
        yield


@pytest.fixture(autouse=True)
async def _fresh_pool():
    """Each test gets a pool it can break without affecting the next."""
    await shutdown_scan_pool()
    process_offload._pool_unavailable_reason = None
    yield
    await shutdown_scan_pool()
    process_offload._pool_unavailable_reason = None


async def test_scan_result_and_file_count_both_cross_the_process_boundary():
    """Returning findings alone would misreport ``files_analyzed``.

    ``get_summary()`` falls back to counting *distinct files that had a finding*
    when ``total_files_scanned`` is 0 — so a scan of 7 files reporting 2 findings
    in 1 file would claim it analysed 1 file. Silently wrong, never raised.
    """
    analyzer = _FakeAnalyzer(project_root="/tmp/example")

    results = await run_directory_scan(analyzer)

    assert results == ["finding:example", "dir:None"]
    assert analyzer.results == results, "the caller's analyzer must carry the child's findings"
    assert analyzer.total_files_scanned == 7, "the scanned-file count must survive the hop"
    assert analyzer.get_summary() == {"total": 2, "files_analyzed": 7}


async def test_directory_argument_reaches_the_child():
    analyzer = _FakeAnalyzer(project_root="/tmp/example")
    await run_directory_scan(analyzer, "/tmp/example/sub")
    assert analyzer.results[1] == "dir:/tmp/example/sub"


async def test_semantic_analysis_is_off_in_the_child():
    """Semantic analysis holds Redis/ChromaDB handles, which do not pickle.

    ``analyze_directory`` is regex+AST only — the semantic path is
    ``analyze_directory_async`` — so a worker never needs it, and constructing it
    there would open connections from a short-lived process.
    """
    captured = {}

    class _Recorder(_FakeAnalyzer):
        def __init__(self, **kwargs):
            captured.update(kwargs)
            super().__init__(**kwargs)

    # Called directly rather than through the pool: the assertion is about the
    # kwargs the child constructor receives, and a spawned child cannot write
    # back into this process's dict.
    process_offload._scan_in_child(_Recorder, "/tmp/example", ["venv"], None)

    assert captured["use_semantic_analysis"] is False
    assert captured["project_root"] == "/tmp/example"
    assert captured["exclude_patterns"] == ["venv"]


class _TickLatency(NamedTuple):
    """A heartbeat's median wakeup delay, with a scan in flight and without."""

    busy_ms: float
    idle_ms: float
    busy_ticks: int
    idle_ticks: int
    pool_unavailable: str | None


def _median_ms(samples: list[float]) -> float:
    ordered = sorted(samples)
    return ordered[len(ordered) // 2] * 1000.0


def _raise_if_a_window_starved(busy: list[float], idle: list[float]) -> None:
    """Tell a blockage regression apart from ordinary runner contention (#15266).

    The idle windows bracket the busy one in time (see
    ``_tick_latency_during_scan``), so if they are healthy while the busy
    window is not, nothing external explains it — the scan itself is what
    stopped the loop. That is total blockage, the worst-case version of the
    exact regression #12866 exists to catch, and it must fail on the spot, as
    an ordinary ``AssertionError``, never retried: retrying a real regression
    is how a real regression hides, and averaging it away is worse than
    failing loudly with a slower message.

    Either window short with no such asymmetry to pin on the scan — both
    starved, or only the idle one — says the loop was generally unable to
    keep up rather than blocked specifically by the scan. That is the
    ordinary-contention case ``measure_with_starvation_retry`` exists for, so
    it raises ``MeasurementStarved`` instead: retried, not failed outright.
    See that function's docstring for why it cannot make this call by itself.
    """
    busy_starved = len(busy) < _MIN_TICKS_PER_WINDOW
    idle_starved = len(idle) < _MIN_TICKS_PER_WINDOW

    if busy_starved and not idle_starved:
        raise AssertionError(
            f"the heartbeat produced only {len(busy)} ticks while the scan ran, "
            f"against {len(idle)} on the surrounding idle loop — the loop was "
            "healthy before and after the scan, so the scan itself is what "
            "stopped it. That is total blockage, not a starved runner, and "
            "this failure is not retried."
        )
    if busy_starved or idle_starved:
        starved_where = "the scan window" if busy_starved else "the idle window"
        raise MeasurementStarved(
            f"{starved_where} produced too few ticks to median (busy={len(busy)}, "
            f"idle={len(idle)}, need >= {_MIN_TICKS_PER_WINDOW} each) — nothing "
            "singles out the scan as the cause, so this looks like a generally "
            "starved runner rather than a blockage, and is retried rather than "
            "failed outright"
        )


async def _tick_latency_during_scan(force_thread: bool) -> _TickLatency:
    """Time a 5 ms heartbeat while a GIL-bound scan runs, and on the quiet loop.

    The idle windows are the yardstick: the same quantity as the measurement,
    on the same loop in the same process, taken a fraction of a second either
    side of it, differing only in whether a scan was in flight. Runner load
    raises both terms and the ratio falls back toward 1.0, so a busy machine
    makes the caller's budget more conservative rather than more likely to fire —
    provided the load is comparable across the three windows, which is why the
    baseline brackets the measurement instead of preceding it. A burst confined
    to the scan window alone still moves the ratio up; see
    ``assert_within_baseline_ratio`` for what that premise does and does not buy.
    """
    await shutdown_scan_pool()
    process_offload._pool_unavailable_reason = "forced for measurement" if force_thread else None

    delays: list[float] = []
    beating = True

    async def heartbeat():
        while beating:
            started = time.monotonic()
            await asyncio.sleep(_HEARTBEAT_SECONDS)
            delays.append(time.monotonic() - started)

    def drain() -> list[float]:
        taken = list(delays)
        delays.clear()
        return taken

    beat = asyncio.create_task(heartbeat())
    await asyncio.sleep(0.05)
    await run_directory_scan(_BurnCPU(project_root="/tmp"))  # warm the pool

    drain()
    await asyncio.sleep(_IDLE_BASELINE_WINDOW_SECONDS)
    idle = drain()

    await run_directory_scan(_BurnCPU(project_root="/tmp"))
    busy = drain()

    # Read before the reset below, or the caller's skip guard can never fire: on
    # a host that forbids process creation the scan quietly runs in-thread and
    # the comparison would report a regression that is really an environment.
    unavailable = None if force_thread else process_offload._pool_unavailable_reason

    # Resampled with no settling gap, deliberately: this scan leaves nothing
    # behind that could still be taxing the loop, so the first tick after it is
    # already an idle one. A workload whose effects outlive it — pool teardown,
    # a GC pause — would need a gap here, or that tax would land in the BASELINE
    # and shrink the ratio, weakening the very detection this exists for.
    await asyncio.sleep(_IDLE_BASELINE_WINDOW_SECONDS)
    idle += drain()

    beating = False
    beat.cancel()
    await shutdown_scan_pool()
    process_offload._pool_unavailable_reason = None

    # #15266's review: a starved window and a blockage regression are not
    # the same thing, and only the surrounding idle windows can tell them
    # apart — see _raise_if_a_window_starved.
    _raise_if_a_window_starved(busy, idle)
    return _TickLatency(_median_ms(busy), _median_ms(idle), len(busy), len(idle), unavailable)


async def test_a_scan_in_a_process_does_not_delay_the_event_loop():
    """The property #12866 is about, measured against the old behaviour.

    Tick *count* does not discriminate: CPython hands the GIL over every switch
    interval, so the loop still runs — it just runs *late*. Measured here, a 5 ms
    sleep takes ~10.7 ms under ``asyncio.to_thread`` and ~5.3 ms under the pool.
    That per-wakeup tax, compounded across a request's awaits, is how a 25 ms
    endpoint became a 12 s one.

    Compared within the test rather than against a fixed threshold, so a loaded
    CI runner shifts both numbers together instead of flaking.

    A WINDOW TOO SHORT TO MEDIAN IS A RETRY, NOT A SKIP OR A PASS — BUT ONLY IF
    NOTHING PINS THE SHORTFALL ON THE SCAN (#15266, and its own review). A
    runner can starve the heartbeat below ``_MIN_TICKS_PER_WINDOW`` before
    either scan even starts, which says nothing about the code below — but
    neither does silently passing nor silently skipping past it, which is how
    a real regression would hide. ``measure_with_starvation_retry`` retakes
    that window up to ``_MAX_STARVATION_RETRIES`` times and only THEN fails,
    with a message naming persistent starvation rather than a budget breach.

    A near-empty window is NOT always that ambiguous, though: total blockage —
    the scan stalling the loop so completely almost nothing gets measured — is
    the worst-case version of the exact regression #12866 exists to catch, and
    it produces a near-empty window too. ``_raise_if_a_window_starved`` tells
    the two apart using the idle windows that bracket the scan: if they are
    healthy while only the scan window is not, nothing external explains it,
    so that raises a plain, non-retried ``AssertionError`` instead of
    ``MeasurementStarved`` — scored on its first and only attempt, exactly like
    the ratio assertions below, which run outside this call and are never
    retried either way. Retrying is reserved for the case with no such
    asymmetry: both windows short, or only the idle one — a scan that
    measurably delays or blocks the loop fails here every time, retries or
    not.
    """
    in_thread = await measure_with_starvation_retry(
        lambda: _tick_latency_during_scan(force_thread=True),
        max_attempts=_MAX_STARVATION_RETRIES,
        what="in-thread heartbeat window",
    )
    in_process = await measure_with_starvation_retry(
        lambda: _tick_latency_during_scan(force_thread=False),
        max_attempts=_MAX_STARVATION_RETRIES,
        what="in-process heartbeat window",
    )

    if in_process.pool_unavailable:
        pytest.skip(f"process pool unavailable here: {in_process.pool_unavailable}")

    # Measured ratio is ~0.5; 0.75 leaves headroom while still failing outright
    # if the scan ever stops being isolated.
    assert in_process.busy_ms < in_thread.busy_ms * 0.75, (
        f"a scan still delays the event loop: {in_process.busy_ms:.1f}ms median tick "
        f"in-process vs {in_thread.busy_ms:.1f}ms in-thread — expected a clear improvement"
    )
    # And the loop should be barely taxed at all — measured against the ticks it
    # was serving moments earlier with nothing running, not against a clock.
    assert_within_baseline_ratio(
        in_process.busy_ms,
        in_process.idle_ms,
        _TICK_BUDGET_VS_IDLE,
        f"5ms heartbeat during an offloaded scan ({in_process.busy_ticks} ticks " f"vs {in_process.idle_ticks} idle)",
    )


def test_scan_only_starvation_is_an_assertion_error_not_measurement_starved():
    """The blockage regression's signature: idle healthy, busy near-empty (#15266).

    Pins ``_raise_if_a_window_starved``'s discrimination directly: this must
    NOT be ``MeasurementStarved``, or a caller retrying only that type would
    retry the worst-case regression instead of failing on it immediately.
    """
    busy = [0.005]
    idle = [0.005] * _MIN_TICKS_PER_WINDOW

    with pytest.raises(AssertionError) as excinfo:
        _raise_if_a_window_starved(busy, idle)

    assert not isinstance(excinfo.value, MeasurementStarved), (
        "scan-only starvation must raise a plain AssertionError, not "
        "MeasurementStarved, or measure_with_starvation_retry will retry a "
        "real regression"
    )
    assert "not retried" in str(excinfo.value)


def test_both_windows_starved_is_measurement_starved_and_retryable():
    """No asymmetry to pin on the scan: ordinary contention, not a blockage."""
    with pytest.raises(MeasurementStarved):
        _raise_if_a_window_starved([0.005], [0.005])


def test_idle_only_starved_is_also_measurement_starved():
    """The busy window was fine — nothing implicates the scan either."""
    busy = [0.005] * _MIN_TICKS_PER_WINDOW
    idle = [0.005]
    with pytest.raises(MeasurementStarved):
        _raise_if_a_window_starved(busy, idle)


def test_two_healthy_windows_raise_nothing():
    busy = [0.005] * _MIN_TICKS_PER_WINDOW
    idle = [0.005] * _MIN_TICKS_PER_WINDOW
    _raise_if_a_window_starved(busy, idle)  # must not raise


async def test_scan_only_starvation_fails_on_the_first_attempt_without_retrying():
    """The case that matters most (#15266's review): no 3x-slower detour."""
    calls = 0

    async def measure():
        nonlocal calls
        calls += 1
        _raise_if_a_window_starved([0.005], [0.005] * _MIN_TICKS_PER_WINDOW)

    with pytest.raises(AssertionError, match="not retried"):
        await measure_with_starvation_retry(measure, max_attempts=_MAX_STARVATION_RETRIES, what="scan-only")

    assert calls == 1, "a blockage regression must fail on its first attempt, never retried"


async def test_both_windows_starved_retries_to_the_bounded_ceiling():
    calls = 0

    async def measure():
        nonlocal calls
        calls += 1
        _raise_if_a_window_starved([0.005], [0.005])

    with pytest.raises(AssertionError, match="starved on all"):
        await measure_with_starvation_retry(measure, max_attempts=_MAX_STARVATION_RETRIES, what="both-starved")

    assert calls == _MAX_STARVATION_RETRIES, "ordinary contention retries to the ceiling, not once"


async def test_the_responsiveness_budget_cannot_pass_without_a_measurement():
    """A vacuity probe for the budget above (#15221).

    The failure being guarded against is a budget that goes green because the
    heartbeat never ran, the scan never started, or a refactor handed the
    assertion a stub — the same way a wall-clock ceiling passes on an idle box
    whether or not the code under it works. Every degenerate input must raise.
    """
    for measured_ms, baseline_ms, why in [
        (0.0, 5.0, "a heartbeat that never ticked"),
        (-1.0, 5.0, "a negative measurement"),
        (None, 5.0, "no measurement at all"),
        (5.0, 0.0, "a baseline that never ticked"),
        (None, None, "neither term measured"),
    ]:
        with pytest.raises(AssertionError):
            assert_within_baseline_ratio(measured_ms, baseline_ms, _TICK_BUDGET_VS_IDLE, why)

    # Positive control, so the probe is not merely watching an assertion that
    # can never pass: a real pair inside budget still goes green.
    assert_within_baseline_ratio(5.1, 5.0, _TICK_BUDGET_VS_IDLE, "vacuity-probe control")


async def test_run_isolated_forwards_args_and_kwargs():
    """The non-BaseCodeAnalyzer scanners take positional and keyword arguments."""

    result = await run_isolated(
        _FakeAnalyzer, {"project_root": "/tmp/example"}, "analyze_directory", "/tmp/example/sub"
    )
    assert result == ["finding:example", "dir:/tmp/example/sub"]


async def test_a_failed_scan_does_not_poison_every_later_request():
    """A dead child breaks the whole pool — every later submit raises BrokenProcessPool.

    So the pool is dropped on failure and the next request gets a fresh one.
    Without this, one OOM-killed scan bricks code-intelligence until restart.
    """
    with pytest.raises(RuntimeError):
        await run_isolated(_Boom, {}, "analyze_directory")

    analyzer = _FakeAnalyzer(project_root="/tmp/example")
    await run_directory_scan(analyzer)
    assert analyzer.total_files_scanned == 7, "the pool did not recover after a failed scan"


async def test_a_celery_worker_process_scans_in_a_thread(monkeypatch):
    """Its processes are daemonic, and a daemonic process may start no children (#22612)."""
    await shutdown_scan_pool()
    monkeypatch.setattr(process_offload.multiprocessing, "current_process", lambda: SimpleNamespace(daemon=True))

    assert await run_isolated(_FakeAnalyzer, {"project_root": "/tmp/example"}, "analyze_directory") == [
        "finding:example",
        "dir:None",
    ]
    assert process_offload._pool is None


async def test_falls_back_in_thread_when_the_pool_cannot_start():
    """Some sandboxes forbid process creation.

    Failing every code-intelligence endpoint there would be worse than the stalls
    this exists to prevent — but the fallback is logged, never silent.
    """
    await shutdown_scan_pool()
    process_offload._pool_unavailable_reason = "forced for test"

    analyzer = _FakeAnalyzer(project_root="/tmp/example")
    results = await run_directory_scan(analyzer)

    assert results == ["finding:example", "dir:None"]
    assert analyzer.total_files_scanned == 7, "the in-thread path must populate state too"


async def test_shutdown_is_idempotent():
    """Called from the lifespan and again after a failed scan."""
    await run_directory_scan(_FakeAnalyzer(project_root="/tmp/example"))
    await shutdown_scan_pool()
    await shutdown_scan_pool()
    assert process_offload._pool is None


#: The highest niceness Linux grants; ``os.nice`` stops there, so a runner started niced cannot go past it.
_NICE_CEILING = 19


def _worker_nice() -> int:
    return os.nice(0)


async def test_pool_workers_run_at_a_lowered_priority_and_the_backend_does_not() -> None:
    """#20483: two workers at nice 0 competed with the API during a codebase analysis."""
    before = os.nice(0)
    pool = await process_offload._get_pool()
    assert pool is not None
    worker = await asyncio.get_running_loop().run_in_executor(pool, _worker_nice)
    await process_offload.shutdown_scan_pool()
    assert worker == min(before + process_offload._WORKER_NICE, _NICE_CEILING)
    assert os.nice(0) == before


class _ThreadNiceness:
    def read(self) -> int:
        return os.getpriority(os.PRIO_PROCESS, threading.get_native_id())


def _fresh_scan_threads(monkeypatch) -> None:
    monkeypatch.setattr(process_offload.multiprocessing, "current_process", lambda: SimpleNamespace(daemon=True))
    threads = ThreadPoolExecutor(max_workers=1, initializer=process_offload._lower_thread_priority)
    monkeypatch.setattr(process_offload, "_scan_threads", threads)


@pytest.mark.skipif(sys.platform != "linux", reason="a thread's own priority is a Linux facility")
async def test_a_worker_process_scans_on_a_thread_of_lowered_priority(monkeypatch):
    await shutdown_scan_pool()
    _fresh_scan_threads(monkeypatch)
    before = _ThreadNiceness().read()

    assert await run_isolated(_ThreadNiceness, {}, "read") >= process_offload._WORKER_NICE
    assert _ThreadNiceness().read() == before, "only the scan thread is lowered"


async def test_a_priority_that_cannot_be_lowered_does_not_fail_the_scan(monkeypatch):
    await shutdown_scan_pool()
    _fresh_scan_threads(monkeypatch)
    monkeypatch.setattr(process_offload.os, "setpriority", MagicMock(side_effect=PermissionError), raising=False)

    assert await run_isolated(_FakeAnalyzer, {"project_root": "/tmp/example"}, "analyze_directory")
