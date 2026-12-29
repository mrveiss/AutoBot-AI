# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Prometheus scrape handler: bounded cardinality and bounded queries (#14361, #14362).

#14361: ``_generate_prometheus_metrics`` used to emit ``trace_id`` as a label on
``autobot_trace_duration_ms`` — a new series per request, retained by Prometheus
forever. Replaced with a real histogram bucketed by duration and labeled only by
``status`` (a small, bounded set). Per-request correlation remains queryable
through the existing authenticated ``/performance/traces`` routes.

#14362: ``get_prometheus_metrics`` ran two queries with no ``LIMIT`` — every
``PerformanceTrace`` row from the last hour, and every ``SLODefinition`` row with
the ``enabled`` filter applied in Python after the fetch. Query cost scaled with
table size on every scrape, and the route is intentionally unauthenticated
(#14339 — Prometheus cannot authenticate), so nothing gates how often it is hit.

First fix attempt added a ``.limit(...)`` to the traces fetch. Review caught that
this breaks the *contract* a histogram's ``_count``/``_sum`` fields carry: they
must be the exact total for the window, and a `LIMIT`-ed fetch makes them
describe a capped sample while presenting themselves as the total — silently,
with nothing in the emitted text to signal the truncation. The actual fix
computes ``_count``/``_sum``/the per-bucket counts as SQL-side aggregates
(``COUNT``/``SUM``/``SUM(CASE ...)``) over the full cutoff-filtered set in
``_fetch_trace_duration_histograms`` — no ``PerformanceTrace`` row is ever
materialized for this endpoint, so there is nothing to cap and the result is
both correct and cheaper. The SLO query's ``enabled`` filter is pushed into
SQL, and a short TTL cache means duplicate/overlapping scrapes inside one
interval reuse the same aggregate query pair instead of re-running it.

Strategy for the DB-backed tests (mirrors ``tests/api/test_slm_endpoints.py``):
the root conftest stubs ``sqlalchemy``/``models.database``/``config`` as
MagicMocks for import-time safety, so the real ``sqlalchemy``/``models.database``
modules are loaded once here and swapped in to import ``api.performance`` with
genuine ORM machinery, then driven against a real in-memory SQLite
``AsyncSession`` (aiosqlite) — the aggregate SQL (``GROUP BY``, ``SUM(CASE...)``)
is what is under test, so a session backed by a stub that echoes back whatever
list it is handed would prove nothing. ``config.settings`` stays a MagicMock —
the one attribute the handler reads (``metrics_cache_ttl_seconds``) is set
directly per test, which exercises exactly what the handler reads without
needing to real-load ``config`` (which touches env files and network probes at
import time).
"""

from __future__ import annotations

import importlib
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from _real_orm_import import build_real_modules, real_modules_swapped
from prometheus_client.parser import text_string_to_metric_families

pytest.importorskip("fastapi")
pytest.importorskip("aiosqlite")

_SLM_ROOT = Path(__file__).resolve().parents[2]
if str(_SLM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SLM_ROOT))

_REAL_MODULES = build_real_modules(("models.database",))


def _load_api_module(dotted: str):
    """Import a real ``api.*`` router module under the real-module swap."""
    with real_modules_swapped(_REAL_MODULES):
        # its SLO calculation too: another test may have imported it over the stubs
        for name in (dotted, "services.slo_compliance"):
            sys.modules.pop(name, None)
        return importlib.import_module(dotted)


with real_modules_swapped(_REAL_MODULES):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Import under the swap once; the bound references (real PerformanceTrace,
# SLODefinition, select, ...) survive after stubs are restored.
performance = _load_api_module("api.performance")
_db_models = _REAL_MODULES["models.database"]
Base = _db_models.Base
PerformanceTrace = _db_models.PerformanceTrace
SLODefinition = _db_models.SLODefinition


async def _close_session_and_engine(session, engine) -> None:
    """Close *session*, then dispose *engine* — see #13329 for why not __aexit__."""
    try:
        await session.close()
    finally:
        await engine.dispose()


@pytest.fixture
async def db():
    """A fresh real in-memory SQLite AsyncSession per test."""
    with real_modules_swapped(_REAL_MODULES):
        engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
            "sqlite+aiosqlite:///:memory:"
        )
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    session = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        engine, expire_on_commit=False
    )()
    try:
        yield session
    finally:
        await _close_session_and_engine(session, engine)


@pytest.fixture(autouse=True)
def _metrics_settings(monkeypatch):
    """Reset the one setting this handler reads before every test.

    ``config.settings`` is the root conftest's MagicMock stub; setting the
    attribute directly is equivalent to the real ``Settings`` field the
    handler reads (``config.py``: ``metrics_cache_ttl_seconds``), without
    real-loading ``config`` (which touches env files and network probes at
    import time). Defaults to 0 so tests that do not care about caching get a
    fresh query every call; tests that DO care override it explicitly.
    """
    monkeypatch.setattr(performance.settings, "metrics_cache_ttl_seconds", 0, raising=False)


def _trace(trace_id: str, status: str, duration_ms: float, age_seconds: int = 0) -> PerformanceTrace:
    return PerformanceTrace(
        trace_id=trace_id,
        name="op",
        status=status,
        duration_ms=duration_ms,
        created_at=datetime.now(timezone.utc) - timedelta(seconds=age_seconds),
    )


def _slo(slo_id: str, name: str, enabled: bool) -> SLODefinition:
    return SLODefinition(
        slo_id=slo_id,
        name=name,
        target_percent=99.9,
        metric_type="latency",
        threshold_value=100.0,
        threshold_unit="ms",
        enabled=enabled,
    )


def _series_label_keys(text: str) -> set[str]:
    """Every distinct label key used across the trace-duration series."""
    keys: set[str] = set()
    for line in text.splitlines():
        if not line.startswith("autobot_trace_duration_ms"):
            continue
        match = re.search(r"\{([^}]*)\}", line)
        if not match:
            continue
        for pair in match.group(1).split(","):
            keys.add(pair.split("=", 1)[0])
    return keys


def _series_lines(text: str) -> list[str]:
    """Every trace-duration series line, with the sample value stripped.

    Stripping the value isolates the *shape* (metric name + labels) so two
    renders with different durations but the same status set compare equal.
    """
    lines = []
    for line in text.splitlines():
        if line.startswith("autobot_trace_duration_ms") and not line.startswith("#"):
            name_and_labels = line.rsplit(" ", 1)[0]
            lines.append(name_and_labels)
    return lines


# ---------------------------------------------------------------------------
# #14361 — cardinality
# ---------------------------------------------------------------------------
#
# All three tests below go through the real DB and `_get_prometheus_metrics_text`
# (not hand-built `_StatusHistogram` inputs) because the cardinality claim is
# about the whole pipeline: many distinct trace rows in SQLite must not turn
# into many distinct series in the rendered text. Feeding the generator
# pre-aggregated-by-status data would make the bound true by construction and
# prove nothing about `_fetch_trace_duration_histograms`.


async def test_series_shape_does_not_scale_with_trace_count(db):
    """Five rows or five hundred: the emitted series set must be identical.

    Before the fix, one line was emitted per trace (labeled by trace_id), so
    this would have failed outright — series count scaled 1:1 with trace count.
    """
    statuses = ("ok", "error")

    for i in range(5):
        db.add(_trace(f"trace-{i}", statuses[i % 2], float(i + 1)))
    await db.commit()
    small_text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())
    small_series = set(_series_lines(small_text))

    for i in range(5, 500):
        db.add(_trace(f"trace-{i}", statuses[i % 2], float(i + 1)))
    await db.commit()
    large_text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())
    large_series = set(_series_lines(large_text))

    assert small_series, "no series were emitted at all — the histogram generator regressed"
    assert small_series == large_series, (
        "the emitted series shape changed with trace count — cardinality must be a "
        "function of (buckets x statuses) only (#14361)"
    )


async def test_no_per_request_identifier_in_the_label_set(db):
    """A realistic mix of distinct requests must not leak a per-request label.

    Asserts on the label *keys* — not merely that one particular string is
    absent — because the invariant is "no per-request identifier ever
    becomes a label", not "this specific trace_id string never appears".
    """
    statuses = ("ok", "error", "timeout")
    trace_ids = [f"req-{i:04d}" for i in range(250)]
    for i, trace_id in enumerate(trace_ids):
        db.add(_trace(trace_id, statuses[i % 3], float(1 + (i * 37) % 20000)))
    await db.commit()

    text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())

    label_keys = _series_label_keys(text)
    assert label_keys, "no labels were emitted at all — the histogram generator regressed"
    assert label_keys <= {"status", "le"}, f"a per-request identifier leaked into the label set: {label_keys}"

    for trace_id in trace_ids:
        assert trace_id not in text, f"{trace_id} appears verbatim in the scrape output"


async def test_histogram_is_a_real_histogram_not_one_line_per_trace(db):
    """bucket/sum/count must all be present — the old shape had none of them."""
    db.add(_trace("t1", "ok", 5.0))
    db.add(_trace("t2", "ok", 15000.0))
    await db.commit()

    text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())

    assert 'autobot_trace_duration_ms_bucket{status="ok",le="+Inf"} 2' in text
    assert 'autobot_trace_duration_ms_count{status="ok"} 2' in text
    assert 'autobot_trace_duration_ms_sum{status="ok"} 15005.0' in text


# ---------------------------------------------------------------------------
# #14362 — bounded queries
# ---------------------------------------------------------------------------


async def test_count_and_sum_reflect_the_full_window_not_a_sample(db):
    """The review finding, made concrete: `_count`/`_sum` are a histogram's
    authoritative-total fields. This PR's first attempt populated them from a
    ``.limit(100)``-ed fetch, so a window with more than 100 rows silently
    under-reported both — the exact defect review caught. 150 rows,
    comfortably past that old cap, must ALL be counted and summed.

    This is the test that must fail against a `.limit(...)`-based fetch: with
    the cap reinstated, `_count` reads 100 (or whatever the cap is) instead of
    150, and this assertion goes red.
    """
    n = 150
    total_duration_ms = 0.0
    for i in range(n):
        duration_ms = float(i + 1)
        total_duration_ms += duration_ms
        db.add(_trace(f"trace-{i}", "ok", duration_ms))
    await db.commit()

    text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())

    assert f'autobot_trace_duration_ms_count{{status="ok"}} {n}' in text, (
        f"_count must equal the true row count for the window ({n}), not a capped " f"sample. Full text:\n{text}"
    )
    assert f'autobot_trace_duration_ms_sum{{status="ok"}} {total_duration_ms}' in text, (
        f"_sum must equal the true total duration for the window ({total_duration_ms}), "
        f"not a capped sample. Full text:\n{text}"
    )


async def test_disabled_slo_never_reaches_the_output(db):
    """The ``enabled`` filter must be enforced by the query, not a Python loop.

    ``_generate_prometheus_metrics`` no longer filters by ``enabled`` at all
    (#14362 pushes that into SQL) — so if the query regresses back to
    ``select(SLODefinition)`` with no WHERE clause, the disabled SLO leaks
    into the output and this goes red.
    """
    db.add(_slo("slo-enabled", "Enabled SLO", enabled=True))
    db.add(_slo("slo-disabled", "Disabled SLO", enabled=False))
    db.add(_trace("trace-1", "ok", 5.0))  # an SLO without traces has no sample (#22160)
    await db.commit()

    text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())

    assert "slo-enabled" in text
    assert "slo-disabled" not in text


async def test_repeated_calls_within_the_ttl_do_not_requery(db, monkeypatch):
    """A second call inside the TTL must not touch the database at all."""
    monkeypatch.setattr(performance.settings, "metrics_cache_ttl_seconds", 60.0, raising=False)

    db.add(_trace("trace-1", "ok", 5.0))
    await db.commit()

    calls = {"n": 0}
    real_execute = db.execute

    async def counting_execute(stmt):
        calls["n"] += 1
        return await real_execute(stmt)

    monkeypatch.setattr(db, "execute", counting_execute)

    cache = performance._MetricsCache()
    first = await performance._get_prometheus_metrics_text(db, cache=cache)
    assert (
        calls["n"] == 2
    ), f"expected exactly 2 queries (trace-duration aggregate + SLOs) on the first call, got {calls['n']}"

    second = await performance._get_prometheus_metrics_text(db, cache=cache)
    assert first == second
    assert calls["n"] == 2, f"a call inside the TTL re-queried the database: {calls['n']} total calls"


async def test_the_cache_expires_and_requeries_after_the_ttl(db, monkeypatch):
    """The TTL is not infinite — a genuine scrape after it elapses sees fresh data."""
    monkeypatch.setattr(performance.settings, "metrics_cache_ttl_seconds", 1.0, raising=False)

    db.add(_trace("trace-1", "ok", 5.0))
    await db.commit()

    fake_clock = [1_000.0]
    monkeypatch.setattr(performance.time, "monotonic", lambda: fake_clock[0])

    calls = {"n": 0}
    real_execute = db.execute

    async def counting_execute(stmt):
        calls["n"] += 1
        return await real_execute(stmt)

    monkeypatch.setattr(db, "execute", counting_execute)

    cache = performance._MetricsCache()
    await performance._get_prometheus_metrics_text(db, cache=cache)
    assert calls["n"] == 2

    fake_clock[0] += 2.0  # past the 1s TTL
    await performance._get_prometheus_metrics_text(db, cache=cache)
    assert calls["n"] == 4, f"expected a fresh pair of queries once the TTL elapsed, got {calls['n']} total calls"


# ---------------------------------------------------------------------------
# #22160 — SLO compliance is measured, and "no data" without traces
# ---------------------------------------------------------------------------


async def _overview(db):
    return await performance.get_performance_overview(db, {}, 24)


@pytest.fixture
def _slow_traces_limit(monkeypatch):
    monkeypatch.setattr(performance.settings, "top_slow_traces_limit", 10, raising=False)


async def test_an_slo_without_traces_has_no_compliance_anywhere(db, _slow_traces_limit):
    db.add(_slo("slo-1", "Latency", enabled=True))
    await db.commit()

    overview = await _overview(db)
    text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())

    assert (overview.slo_compliance_percent, overview.active_slos, overview.total_traces) == (None, 1, 0)
    assert "autobot_slo_compliance_percent{" not in text


async def test_traces_without_an_slo_have_no_compliance_either(db, _slow_traces_limit):
    db.add(_trace("trace-1", "ok", 5.0))
    await db.commit()

    overview = await _overview(db)

    assert (overview.slo_compliance_percent, overview.total_traces) == (None, 1)


async def test_compliance_is_counted_from_the_traces(db, _slow_traces_limit):
    """Three of four traces are within 100 ms; the disabled SLO, which none meets, is left out."""
    never = _slo("slo-off", "Off", enabled=False)
    never.threshold_value = 0.0
    db.add_all([_slo("slo-1", "Latency", enabled=True), never])
    db.add_all([_trace(f"trace-{i}", "ok", ms) for i, ms in enumerate((5.0, 50.0, 100.0, 500.0))])
    await db.commit()

    overview = await _overview(db)
    text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())

    assert overview.slo_compliance_percent == 75.0
    assert 'autobot_slo_compliance_percent{slo_id="slo-1",name="Latency"} 75.0' in text


@pytest.mark.parametrize(
    ("metric_type", "threshold", "unit", "expected"),
    [
        ("availability", 0.0, "%", 75.0),
        ("error_rate", 25.0, "%", 100.0),
        ("error_rate", 24.0, "%", 0.0),
        # Stored before the server refused them: a threshold in a foreign unit judges nothing (#24112).
        ("something_new", 1.0, "ms", None),
        ("error_rate", 25.0, "ms", None),
        ("throughput", 500.0, "ms", None),
        ("latency", 500.0, "%", None),
        ("availability", 0.0, "ms", 75.0),  # its threshold is not used
    ],
)
async def test_each_metric_type_judges_the_status_of_the_traces(db, metric_type, threshold, unit, expected):
    slo = _slo("slo-1", "SLO", enabled=True)
    slo.metric_type, slo.threshold_value, slo.threshold_unit = metric_type, threshold, unit
    db.add(slo)
    db.add_all([_trace("trace-0", "error", 5.0), *(_trace(f"trace-{i}", "ok", 5.0) for i in (1, 2, 3))])
    await db.commit()

    assert await performance.slo_compliance(db, slo) == expected


async def test_only_the_traces_of_its_window_and_node_count(db):
    slo = _slo("slo-1", "SLO", enabled=True)
    slo.window_days, slo.node_id = 1, "node-a"
    wanted, old = _trace("trace-1", "ok", 5.0), _trace("trace-2", "ok", 500.0, age_seconds=2 * 86400)
    wanted.source_node_id = old.source_node_id = "node-a"
    db.add_all([slo, wanted, old, _trace("trace-3", "ok", 500.0)])
    await db.commit()

    assert await performance.slo_compliance(db, slo) == 100.0


@pytest.mark.parametrize("days", [1_000_000, 2**31 - 1])
async def test_a_stored_window_longer_than_a_year_is_cut_to_a_year(db, days):
    slo = _slo("slo-1", "SLO", enabled=True)
    slo.window_days = days
    traces = [_trace("trace-1", "ok", 5.0), _trace("trace-2", "ok", 500.0, age_seconds=400 * 86400)]
    db.add_all([slo, *traces])
    await db.commit()

    assert await performance.slo_compliance(db, slo) == 100.0


async def test_an_slo_name_reaches_the_scraper_as_it_was_typed(db):
    name = 'API "fast" \\ lane\nsecond line'
    db.add_all([_slo("slo-1", name, enabled=True), _trace("trace-1", "ok", 5.0)])
    await db.commit()

    text = await performance._get_prometheus_metrics_text(db, cache=performance._MetricsCache())

    samples = [sample for family in text_string_to_metric_families(text) for sample in family.samples]
    named = [s.labels["name"] for s in samples if s.name == "autobot_slo_compliance_percent"]
    assert named == [name]


async def test_a_latency_threshold_in_seconds_is_compared_in_seconds(db):
    slo = _slo("slo-1", "SLO", enabled=True)
    slo.threshold_value, slo.threshold_unit = 2.0, "s"
    db.add_all([slo, _trace("trace-1", "ok", 1500.0), _trace("trace-2", "ok", 2500.0)])
    await db.commit()

    assert await performance.slo_compliance(db, slo) == 50.0


# ---------------------------------------------------------------------------
# #24112 — an SLO on throughput is judged, and one that cannot be judged is refused
# ---------------------------------------------------------------------------


def _throughput(threshold: float) -> SLODefinition:
    slo = _slo("slo-1", "Throughput", enabled=True)
    slo.metric_type, slo.threshold_unit = "throughput", "rpm"
    slo.threshold_value, slo.window_days = threshold, 1
    return slo


@pytest.mark.parametrize(
    ("ages_in_minutes", "threshold", "expected"),
    [
        ([10, 5, 1, 0, 0], 0.4, 100.0),  # younger than the window: five in ten minutes, not in a day
        ([10, 5, 1, 0, 0], 0.6, 0.0),
        ([2 * 1440, 10], 0.0005, 100.0),  # older than the window: one in the day
        ([2 * 1440, 10], 0.0008, 0.0),
        ([2 * 1440], 0.0001, 0.0),  # quiet since before the window: that is measured, too
        ([0], 1.0, 100.0),  # the first second does not make 60 a minute, but one
        ([0], 1.5, 0.0),
        ([], 1.0, None),
    ],
)
async def test_throughput_is_judged_by_the_requests_per_minute(db, ages_in_minutes, threshold, expected):
    slo = _throughput(threshold)
    db.add_all([slo, *(_trace(f"trace-{i}", "ok", 5.0, age * 60) for i, age in enumerate(ages_in_minutes))])
    await db.commit()

    assert await performance.slo_compliance(db, slo) == expected


async def test_throughput_of_a_node_counts_only_its_own_traces(db):
    slo = _throughput(0.15)
    slo.node_id = "node-a"
    traces = [_trace("trace-1", "ok", 5.0, 600), *(_trace(f"trace-{i}", "ok", 5.0, 300) for i in (2, 3))]
    traces[0].source_node_id = "node-a"
    db.add_all([slo, *traces])
    await db.commit()

    assert await performance.slo_compliance(db, slo) == 0.0


def _request(metric_type: str, unit: str, **more):
    return performance.SLOCreateRequest(
        name="SLO", target_percent=99, metric_type=metric_type, threshold_value=1, threshold_unit=unit, **more
    )


@pytest.mark.parametrize(
    ("metric_type", "unit"),
    [("latency", "ms"), ("latency", "s"), ("error_rate", "%"), ("availability", "%"), ("throughput", "rpm")],
)
def test_a_metric_takes_the_units_that_belong_to_it(metric_type, unit):
    assert _request(metric_type, unit).threshold_unit == unit


@pytest.mark.parametrize(
    ("metric_type", "unit", "named"),
    [("something_new", "ms", "metric_type"), ("latency", "days", "threshold_unit"), ("throughput", "%", "in rpm")],
)
def test_a_metric_or_unit_that_cannot_be_judged_is_refused(metric_type, unit, named):
    with pytest.raises(ValueError, match=named):
        _request(metric_type, unit)


@pytest.mark.parametrize("days", [0, 366])
def test_a_window_without_days_or_longer_than_a_year_is_refused(days):
    with pytest.raises(ValueError, match="window_days"):
        _request("latency", "ms", window_days=days)
