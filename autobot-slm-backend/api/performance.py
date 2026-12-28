# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM Performance Monitoring API Routes

Comprehensive performance monitoring: distributed tracing, SLO management,
alert rules, and Prometheus-compatible metrics export.
Issue #752 - Comprehensive Performance Monitoring.
"""

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, NamedTuple

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import case, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from config import settings
from models.database import AlertRule, Node, PerformanceTrace, SLODefinition, TraceSpan
from services.auth import get_current_user
from services.database import get_db

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/performance", tags=["performance"])

# Scrape surface, mounted WITHOUT the service-management dependency the rest of
# this router carries (#14339).
#
# Prometheus cannot authenticate. While the metrics route sat on `router`, every
# scrape got 401 and the job had never yielded a sample — so nothing built on
# SLM performance metrics had ever had data, and the only visible symptom was an
# empty panel, indistinguishable from a quiet system.
#
# Same shape the backend already uses for the same reason: a dedicated no-auth
# router for scraping (#1288, api/prometheus_endpoint.py). The path is unchanged,
# so the deployed scrape config starts working without being rewritten.
#
# What it exposes is trace ids, statuses, durations and SLO names — operational
# data, no credentials and no user content. Anything sensitive must not be added
# to this router; put it on `router` above, which is authenticated.
metrics_router = APIRouter(prefix="/performance", tags=["performance"])


# =============================================================================
# Response Models
# =============================================================================


class TraceSpanModel(BaseModel):
    """Trace span data model."""

    span_id: str
    trace_id: str
    parent_span_id: str | None = None
    name: str
    service_name: str
    node_id: str | None = None
    status: str
    duration_ms: float
    start_time: datetime
    end_time: datetime
    attributes: Dict[str, Any] | None = None


class PerformanceTraceModel(BaseModel):
    """Performance trace data model."""

    trace_id: str
    name: str
    source_node_id: str | None = None
    status: str
    duration_ms: float
    span_count: int
    error_message: str | None = None
    metadata: Dict[str, Any] | None = None
    created_at: datetime


class TraceDetailResponse(BaseModel):
    """Detailed trace with all spans."""

    trace: PerformanceTraceModel
    spans: List[TraceSpanModel]


class TracesListResponse(BaseModel):
    """Paginated trace list response."""

    traces: List[PerformanceTraceModel]
    total: int
    page: int
    per_page: int


class SLOModel(BaseModel):
    """SLO definition model."""

    slo_id: str
    name: str
    description: str | None = None
    target_percent: float
    metric_type: str
    threshold_value: float
    threshold_unit: str
    window_days: int
    node_id: str | None = None
    enabled: bool
    current_compliance: float | None = None
    created_at: datetime
    updated_at: datetime


class SLOCreateRequest(BaseModel):
    """SLO creation request."""

    name: str
    description: str | None = None
    target_percent: float = Field(ge=0, le=100)
    metric_type: str
    threshold_value: float
    threshold_unit: str
    window_days: int = 30
    node_id: str | None = None
    enabled: bool = True


class AlertRuleModel(BaseModel):
    """Alert rule model."""

    rule_id: str
    name: str
    description: str | None = None
    metric_type: str
    condition: str
    threshold: float
    duration_seconds: int
    severity: str
    node_id: str | None = None
    notification_channels: List[str] | None = None
    enabled: bool
    last_triggered: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AlertRuleCreateRequest(BaseModel):
    """Alert rule creation request."""

    name: str
    description: str | None = None
    metric_type: str
    condition: str = Field(pattern=r"^(gt|lt|gte|lte|eq)\z")
    threshold: float
    duration_seconds: int = 300
    severity: str = "warning"
    node_id: str | None = None
    notification_channels: List[str] | None = None
    enabled: bool = True


class AlertRuleUpdateRequest(BaseModel):
    """Alert rule update request."""

    name: str | None = None
    description: str | None = None
    metric_type: str | None = None
    condition: str | None = Field(None, pattern=r"^(gt|lt|gte|lte|eq)\z")
    threshold: float | None = None
    duration_seconds: int | None = None
    severity: str | None = None
    node_id: str | None = None
    notification_channels: List[str] | None = None
    enabled: bool | None = None


class NodeMetricsResponse(BaseModel):
    """Per-node performance metrics."""

    node_id: str
    hostname: str
    avg_latency_ms: float
    p50_latency_ms: float
    p95_latency_ms: float
    p99_latency_ms: float
    error_rate_percent: float
    throughput_rpm: float
    total_traces: int


class PerformanceOverviewResponse(BaseModel):
    """Overall performance overview."""

    avg_latency_ms: float
    p95_latency_ms: float
    p99_latency_ms: float
    throughput_rpm: float
    error_rate_percent: float
    total_traces: int
    active_slos: int
    slo_compliance_percent: float | None = Field(..., description="None: no traces to judge an enabled SLO by")
    top_slow_traces: List[Dict[str, Any]]


# =============================================================================
# Helper Functions (Issue #752)
# =============================================================================


def _parse_json_field(value: str | None) -> Dict[str, Any] | None:
    """Parse JSON string field to dict. Helper for performance.py (Issue #752)."""
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _serialize_json_field(value: Any | None) -> str | None:
    """Serialize value to JSON string. Helper for performance.py (Issue #752)."""
    if not value:
        return None
    try:
        return json.dumps(value)
    except (TypeError, ValueError):
        return None


def _calculate_percentile(values: List[float], percentile: int) -> float:
    """Calculate percentile from sorted values. Helper for performance.py (Issue #752)."""
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    index = int(len(sorted_vals) * percentile / 100)
    return sorted_vals[min(index, len(sorted_vals) - 1)]


async def _get_node_hostname(db: AsyncSession, node_id: str) -> str:
    """Get hostname for node_id. Helper for performance.py (Issue #752)."""
    result = await db.execute(select(Node.hostname).where(Node.node_id == node_id))
    hostname = result.scalar_one_or_none()
    return hostname or node_id


def _trace_to_model(trace: PerformanceTrace) -> PerformanceTraceModel:
    """Convert PerformanceTrace to model. Helper for performance.py (Issue #752)."""
    return PerformanceTraceModel(
        trace_id=trace.trace_id,
        name=trace.name,
        source_node_id=trace.source_node_id,
        status=trace.status,
        duration_ms=trace.duration_ms,
        span_count=trace.span_count,
        error_message=trace.error_message,
        metadata=_parse_json_field(trace.metadata_json),
        created_at=trace.created_at,
    )


def _span_to_model(span: TraceSpan) -> TraceSpanModel:
    """Convert TraceSpan to model. Helper for performance.py (Issue #752)."""
    return TraceSpanModel(
        span_id=span.span_id,
        trace_id=span.trace_id,
        parent_span_id=span.parent_span_id,
        name=span.name,
        service_name=span.service_name,
        node_id=span.node_id,
        status=span.status,
        duration_ms=span.duration_ms,
        start_time=span.start_time,
        end_time=span.end_time,
        attributes=_parse_json_field(span.attributes_json),
    )


def _slo_to_model(slo: SLODefinition, compliance: float | None) -> SLOModel:
    """Convert SLODefinition to model. Helper for performance.py (Issue #752)."""
    return SLOModel(
        slo_id=slo.slo_id,
        name=slo.name,
        description=slo.description,
        target_percent=slo.target_percent,
        metric_type=slo.metric_type,
        threshold_value=slo.threshold_value,
        threshold_unit=slo.threshold_unit,
        window_days=slo.window_days,
        node_id=slo.node_id,
        enabled=slo.enabled,
        current_compliance=compliance,
        created_at=slo.created_at,
        updated_at=slo.updated_at,
    )


def _alert_rule_to_model(rule: AlertRule) -> AlertRuleModel:
    """Convert AlertRule to model. Helper for performance.py (Issue #752)."""
    channels = None
    if rule.notification_channels:
        try:
            channels = json.loads(rule.notification_channels)
        except json.JSONDecodeError:
            channels = None
    return AlertRuleModel(
        rule_id=rule.rule_id,
        name=rule.name,
        description=rule.description,
        metric_type=rule.metric_type,
        condition=rule.condition,
        threshold=rule.threshold,
        duration_seconds=rule.duration_seconds,
        severity=rule.severity,
        node_id=rule.node_id,
        notification_channels=channels,
        enabled=rule.enabled,
        last_triggered=rule.last_triggered,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
    )


def _slo_condition(slo: SLODefinition) -> Any:
    """Which traces count for *slo*: the compliant ones, or the errors of an error rate. None: unknown metric."""
    if slo.metric_type == "latency":
        return PerformanceTrace.duration_ms <= slo.threshold_value * (1000 if slo.threshold_unit == "s" else 1)
    status_counted = {"availability": "ok", "error_rate": "error"}.get(slo.metric_type)
    return None if status_counted is None else PerformanceTrace.status == status_counted


async def _calculate_slo_compliance(db: AsyncSession, slo: SLODefinition) -> float | None:
    """How well the traces of its window meet *slo*, in percent; None without traces. Counted in SQL (#22160)."""
    condition = _slo_condition(slo)
    if condition is None:
        return None
    query = select(func.count(PerformanceTrace.id), func.sum(case((condition, 1), else_=0))).where(
        PerformanceTrace.created_at >= datetime.now(timezone.utc) - timedelta(days=slo.window_days)
    )
    if slo.node_id:
        query = query.where(PerformanceTrace.source_node_id == slo.node_id)
    total, counted = (await db.execute(query)).one()
    if not total:
        return None
    percent = int(counted) / total * 100
    if slo.metric_type == "error_rate":
        return 100.0 if percent <= slo.threshold_value else 0.0
    return percent


async def _measure_slos(db: AsyncSession, slos: List[SLODefinition]) -> List[tuple[SLODefinition, float]]:
    """The SLOs that have traces to judge them by, each with its compliance."""
    measured = [(slo, await _calculate_slo_compliance(db, slo)) for slo in slos]
    return [(slo, percent) for slo, percent in measured if percent is not None]


# #14361: fixed, bounded histogram buckets (milliseconds) for
# autobot_trace_duration_ms. Series count is a function of this tuple times
# the (small, bounded) set of trace statuses — never of how many traces
# exist. Matches the fixed-bucket convention used for
# autobot_operation_duration_seconds (autobot_shared/monitoring/prometheus_metrics.py).
_TRACE_DURATION_BUCKETS_MS: tuple[float, ...] = (
    10.0,
    50.0,
    100.0,
    250.0,
    500.0,
    1000.0,
    2500.0,
    5000.0,
    10000.0,
    30000.0,
)


class _StatusHistogram(NamedTuple):
    """One status's worth of the trace-duration histogram, pre-aggregated in SQL.

    `count`/`duration_sum_ms`/`bucket_counts` are computed by
    `_fetch_trace_duration_histograms` as SQL aggregates over the FULL
    cutoff-filtered row set — never over a materialized, capped sample. A
    histogram's `_count`/`_sum` fields carry an authoritative-total contract
    (Prometheus review, #14362); populating them from a `LIMIT`-ed fetch would
    make them describe a sample while presenting themselves as the total for
    the window, and nothing in the emitted text would signal the truncation.
    """

    status: str
    count: int
    duration_sum_ms: float
    bucket_counts: tuple[int, ...]  # cumulative count per _TRACE_DURATION_BUCKETS_MS entry


async def _fetch_trace_duration_histograms(db: AsyncSession, cutoff: datetime) -> List[_StatusHistogram]:
    """Aggregate trace durations into per-status histograms, entirely in SQL.

    #14362 (review): no `PerformanceTrace` row is ever materialized into
    Python — `COUNT`/`SUM`/the per-bucket `SUM(CASE ...)` all run against the
    full cutoff-filtered set in the database, so `_count`/`_sum` are exact
    totals for the window regardless of how many rows exist, and this is
    cheaper than the row-fetching version it replaces (nothing to transfer or
    iterate beyond one row per status).
    """
    bucket_columns = [
        func.sum(case((PerformanceTrace.duration_ms <= bucket, 1), else_=0)).label(f"le_{i}")
        for i, bucket in enumerate(_TRACE_DURATION_BUCKETS_MS)
    ]
    query = (
        select(
            PerformanceTrace.status,
            func.count(PerformanceTrace.id).label("trace_count"),
            func.coalesce(func.sum(PerformanceTrace.duration_ms), 0.0).label("duration_sum_ms"),
            *bucket_columns,
        )
        .where(PerformanceTrace.created_at >= cutoff)
        .group_by(PerformanceTrace.status)
    )
    result = await db.execute(query)

    histograms = []
    for row in result.all():
        bucket_counts = tuple(int(getattr(row, f"le_{i}") or 0) for i in range(len(_TRACE_DURATION_BUCKETS_MS)))
        histograms.append(
            _StatusHistogram(
                status=row.status,
                count=int(row.trace_count),
                duration_sum_ms=float(row.duration_sum_ms or 0.0),
                bucket_counts=bucket_counts,
            )
        )
    return histograms


def _generate_prometheus_metrics(histograms: List[_StatusHistogram], slos: List[tuple[SLODefinition, float]]) -> str:
    """Generate Prometheus text format. Helper for performance.py (Issue #752).

    #14361: `trace_id` used to be a label on this metric, so every request
    produced a brand-new time series that Prometheus retained forever —
    unbounded cardinality. Replaced with a real histogram bucketed by
    duration_ms and labeled only by `status`, a small, bounded set.

    Per-request correlation to a `trace_id` is not carried by this endpoint
    at all any more — `_fetch_trace_duration_histograms` aggregates in SQL
    and never fetches individual trace rows here — but remains fully
    available through the authenticated GET /performance/traces and
    GET /performance/traces/{trace_id} routes below.
    """
    lines = []
    lines.append("# HELP autobot_trace_duration_ms Trace duration in milliseconds")
    lines.append("# TYPE autobot_trace_duration_ms histogram")

    for histogram in sorted(histograms, key=lambda h: h.status):
        for bucket, cumulative in zip(_TRACE_DURATION_BUCKETS_MS, histogram.bucket_counts):
            labels = f'{{status="{histogram.status}",le="{bucket}"}}'
            lines.append(f"autobot_trace_duration_ms_bucket{labels} {cumulative}")
        labels_inf = f'{{status="{histogram.status}",le="+Inf"}}'
        lines.append(f"autobot_trace_duration_ms_bucket{labels_inf} {histogram.count}")
        status_labels = f'{{status="{histogram.status}"}}'
        lines.append(f"autobot_trace_duration_ms_sum{status_labels} {histogram.duration_sum_ms}")
        lines.append(f"autobot_trace_duration_ms_count{status_labels} {histogram.count}")

    lines.append("# HELP autobot_slo_compliance_percent SLO compliance percentage")
    lines.append("# TYPE autobot_slo_compliance_percent gauge")

    for slo, percent in slos:
        labels = f'{{slo_id="{slo.slo_id}",name="{slo.name}"}}'
        lines.append(f"autobot_slo_compliance_percent{labels} {percent}")

    return "\n".join(lines)


class _MetricsCache:
    """Tiny single-entry TTL cache for the rendered Prometheus text (#14362).

    A dedicated instance (not raw module globals) so tests can construct
    their own cache and assert on it without touching process-wide state.

    Single-worker assumption, written down rather than left implicit: this is
    process-local state guarded by an `asyncio.Lock`, which only dedupes
    concurrent scrapes *within one process*. That is correct today because
    the SLM unit starts uvicorn with no `--workers` flag
    (ansible/roles/slm_manager/templates/autobot-slm-backend.service.j2) — one
    process, one cache. The sibling autobot-backend unit DOES pass
    `--workers` (ansible/roles/backend/templates/autobot-backend.service.j2),
    so copying this cache onto a multi-worker service would silently divide
    its benefit by the worker count and let concurrent scrapes observe
    different snapshots, with nothing here to catch it. Move this to Redis
    (or an equivalent shared store) before reusing the pattern on a
    multi-worker unit.
    """

    __slots__ = ("text", "expires_at", "lock")

    def __init__(self) -> None:
        self.text: str | None = None
        self.expires_at: float = 0.0
        self.lock = asyncio.Lock()


_metrics_cache = _MetricsCache()


async def _get_prometheus_metrics_text(db: AsyncSession, cache: "_MetricsCache" = _metrics_cache) -> str:
    """Return rendered Prometheus text, running its queries at most
    once per TTL.

    #14362: this route is intentionally unauthenticated (Prometheus cannot
    authenticate, #14339), so nothing app-level rate-limits it and the nginx
    `limit_req` zone does not apply — Prometheus scrapes this port directly.
    The trace-duration query is a SQL-side aggregate over the full
    cutoff-filtered set (`_fetch_trace_duration_histograms` — no row is ever
    materialized), the SLO query pushes its `enabled` filter into SQL, and
    the assembled text is cached for `settings.metrics_cache_ttl_seconds` so
    a scrape inside the TTL skips every query. An SLO without traces has no
    sample: 0 would read as a missed target (#22160). A DB *session* is
    still checked out on every call via `Depends(get_db)` even on a cache
    hit — the TTL avoids re-querying, not the session checkout itself.
    """
    now = time.monotonic()
    async with cache.lock:
        if cache.text is not None and now < cache.expires_at:
            return cache.text

        cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
        histograms = await _fetch_trace_duration_histograms(db, cutoff)

        slos = await _measure_slos(db, await _fetch_active_slos(db))

        text = _generate_prometheus_metrics(histograms, slos)
        cache.text = text
        cache.expires_at = now + settings.metrics_cache_ttl_seconds
        return text


async def _fetch_active_slos(db: AsyncSession) -> List[SLODefinition]:
    """Fetch the enabled SLOs. Helper for performance.py (Issue #752)."""
    result = await db.execute(select(SLODefinition).where(SLODefinition.enabled.is_(True)))
    return list(result.scalars().all())


async def _fetch_top_slow_traces(db: AsyncSession, cutoff: datetime, limit: int) -> List[Dict[str, Any]]:
    """Fetch top slow traces. Helper for performance.py (Issue #752)."""
    result = await db.execute(
        select(PerformanceTrace)
        .where(PerformanceTrace.created_at >= cutoff)
        .order_by(desc(PerformanceTrace.duration_ms))
        .limit(limit)
    )
    traces = result.scalars().all()
    return [{"trace_id": t.trace_id, "name": t.name, "duration_ms": t.duration_ms} for t in traces]


# =============================================================================
# API Endpoints
# =============================================================================


@router.get("/overview", response_model=PerformanceOverviewResponse)
async def get_performance_overview(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
    hours: int = Query(24, ge=1, le=168),
) -> PerformanceOverviewResponse:
    """Get performance overview with aggregated metrics."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    result = await db.execute(select(PerformanceTrace).where(PerformanceTrace.created_at >= cutoff))
    traces = result.scalars().all()

    # The mean over the enabled SLOs that have traces in their own window; None when none has (#22160)
    slos = await _fetch_active_slos(db)
    measured = [percent for _slo, percent in await _measure_slos(db, slos)]
    slo_compliance = sum(measured) / len(measured) if measured else None
    durations = [t.duration_ms for t in traces]
    errors = sum(1 for t in traces if t.status == "error")
    time_span_minutes = (datetime.now(timezone.utc) - cutoff).total_seconds() / 60

    top_slow_traces = await _fetch_top_slow_traces(db, cutoff, settings.top_slow_traces_limit)

    return PerformanceOverviewResponse(
        avg_latency_ms=sum(durations) / len(durations) if durations else 0.0,
        p95_latency_ms=_calculate_percentile(durations, 95),
        p99_latency_ms=_calculate_percentile(durations, 99),
        throughput_rpm=(len(traces) / time_span_minutes if time_span_minutes > 0 else 0.0),
        error_rate_percent=(errors / len(traces)) * 100 if traces else 0.0,
        total_traces=len(traces),
        active_slos=len(slos),
        slo_compliance_percent=slo_compliance,
        top_slow_traces=top_slow_traces,
    )


@router.get("/traces", response_model=TracesListResponse)
async def get_traces(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
    hours: int = Query(24, ge=1, le=168),
    status_filter: str | None = Query(None, alias="status"),
    node_id: str | None = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
) -> TracesListResponse:
    """Get paginated list of traces with optional filters."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = select(PerformanceTrace).where(PerformanceTrace.created_at >= cutoff)

    if status_filter:
        query = query.where(PerformanceTrace.status == status_filter)
    if node_id:
        query = query.where(PerformanceTrace.source_node_id == node_id)

    count_result = await db.execute(select(func.count(PerformanceTrace.id)).select_from(query.subquery()))
    total = count_result.scalar() or 0

    query = query.order_by(desc(PerformanceTrace.created_at))
    query = query.offset((page - 1) * per_page).limit(per_page)
    result = await db.execute(query)
    traces = result.scalars().all()

    return TracesListResponse(
        traces=[_trace_to_model(t) for t in traces],
        total=total,
        page=page,
        per_page=per_page,
    )


@router.get("/traces/{trace_id}", response_model=TraceDetailResponse)
async def get_trace_detail(
    trace_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> TraceDetailResponse:
    """Get detailed trace with all spans."""
    trace_result = await db.execute(select(PerformanceTrace).where(PerformanceTrace.trace_id == trace_id))
    trace = trace_result.scalar_one_or_none()

    if not trace:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trace {trace_id} not found",
        )

    spans_result = await db.execute(select(TraceSpan).where(TraceSpan.trace_id == trace_id))
    spans = spans_result.scalars().all()

    return TraceDetailResponse(trace=_trace_to_model(trace), spans=[_span_to_model(s) for s in spans])


@router.get("/slos", response_model=List[SLOModel])
async def get_slos(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> List[SLOModel]:
    """Get all SLO definitions with current compliance."""
    result = await db.execute(select(SLODefinition))
    slos = result.scalars().all()

    slo_models = []
    for slo in slos:
        compliance = await _calculate_slo_compliance(db, slo)
        slo_models.append(_slo_to_model(slo, compliance))

    return slo_models


@router.post("/slos", response_model=SLOModel, status_code=status.HTTP_201_CREATED)
async def create_slo(
    request: SLOCreateRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> SLOModel:
    """Create a new SLO definition."""
    slo = SLODefinition(
        slo_id=str(uuid.uuid4()),
        name=request.name,
        description=request.description,
        target_percent=request.target_percent,
        metric_type=request.metric_type,
        threshold_value=request.threshold_value,
        threshold_unit=request.threshold_unit,
        window_days=request.window_days,
        node_id=request.node_id,
        enabled=request.enabled,
    )

    db.add(slo)
    await db.commit()
    await db.refresh(slo)

    compliance = await _calculate_slo_compliance(db, slo)
    return _slo_to_model(slo, compliance)


@router.delete("/slos/{slo_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_slo(
    slo_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
):
    """Delete an SLO definition."""
    result = await db.execute(select(SLODefinition).where(SLODefinition.slo_id == slo_id))
    slo = result.scalar_one_or_none()

    if not slo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SLO {slo_id} not found",
        )

    await db.delete(slo)
    await db.commit()


@router.get("/alerts/rules", response_model=List[AlertRuleModel])
async def get_alert_rules(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> List[AlertRuleModel]:
    """Get all alert rules."""
    result = await db.execute(select(AlertRule))
    rules = result.scalars().all()
    return [_alert_rule_to_model(r) for r in rules]


@router.post("/alerts/rules", response_model=AlertRuleModel, status_code=status.HTTP_201_CREATED)
async def create_alert_rule(
    request: AlertRuleCreateRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> AlertRuleModel:
    """Create a new alert rule."""
    rule = AlertRule(
        rule_id=str(uuid.uuid4()),
        name=request.name,
        description=request.description,
        metric_type=request.metric_type,
        condition=request.condition,
        threshold=request.threshold,
        duration_seconds=request.duration_seconds,
        severity=request.severity,
        node_id=request.node_id,
        notification_channels=_serialize_json_field(request.notification_channels),
        enabled=request.enabled,
    )

    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return _alert_rule_to_model(rule)


@router.put("/alerts/rules/{rule_id}", response_model=AlertRuleModel)
async def update_alert_rule(
    rule_id: str,
    request: AlertRuleUpdateRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> AlertRuleModel:
    """Update an existing alert rule."""
    result = await db.execute(select(AlertRule).where(AlertRule.rule_id == rule_id))
    rule = result.scalar_one_or_none()

    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found",
        )

    if request.name is not None:
        rule.name = request.name
    if request.description is not None:
        rule.description = request.description
    if request.metric_type is not None:
        rule.metric_type = request.metric_type
    if request.condition is not None:
        rule.condition = request.condition
    if request.threshold is not None:
        rule.threshold = request.threshold
    if request.duration_seconds is not None:
        rule.duration_seconds = request.duration_seconds
    if request.severity is not None:
        rule.severity = request.severity
    if request.node_id is not None:
        rule.node_id = request.node_id
    if request.notification_channels is not None:
        rule.notification_channels = _serialize_json_field(request.notification_channels)
    if request.enabled is not None:
        rule.enabled = request.enabled

    await db.commit()
    await db.refresh(rule)
    return _alert_rule_to_model(rule)


@router.delete("/alerts/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_alert_rule(
    rule_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
):
    """Delete an alert rule."""
    result = await db.execute(select(AlertRule).where(AlertRule.rule_id == rule_id))
    rule = result.scalar_one_or_none()

    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found",
        )

    await db.delete(rule)
    await db.commit()


@router.get("/metrics/node/{node_id}", response_model=NodeMetricsResponse)
async def get_node_metrics(
    node_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
    hours: int = Query(24, ge=1, le=168),
) -> NodeMetricsResponse:
    """Get performance metrics for a specific node."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    result = await db.execute(
        select(PerformanceTrace).where(
            PerformanceTrace.source_node_id == node_id,
            PerformanceTrace.created_at >= cutoff,
        )
    )
    traces = result.scalars().all()

    if not traces:
        hostname = await _get_node_hostname(db, node_id)
        return NodeMetricsResponse(
            node_id=node_id,
            hostname=hostname,
            avg_latency_ms=0.0,
            p50_latency_ms=0.0,
            p95_latency_ms=0.0,
            p99_latency_ms=0.0,
            error_rate_percent=0.0,
            throughput_rpm=0.0,
            total_traces=0,
        )

    durations = [t.duration_ms for t in traces]
    errors = sum(1 for t in traces if t.status == "error")
    time_span_minutes = (datetime.now(timezone.utc) - cutoff).total_seconds() / 60
    hostname = await _get_node_hostname(db, node_id)

    return NodeMetricsResponse(
        node_id=node_id,
        hostname=hostname,
        avg_latency_ms=sum(durations) / len(durations),
        p50_latency_ms=_calculate_percentile(durations, 50),
        p95_latency_ms=_calculate_percentile(durations, 95),
        p99_latency_ms=_calculate_percentile(durations, 99),
        error_rate_percent=(errors / len(traces)) * 100,
        throughput_rpm=(len(traces) / time_span_minutes if time_span_minutes > 0 else 0.0),
        total_traces=len(traces),
    )


@metrics_router.get("/metrics/prometheus")
async def get_prometheus_metrics(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    """Export metrics in Prometheus text format.

    #14362: the trace-duration histogram is a SQL-side aggregate over the
    full window (no row LIMIT — `_count`/`_sum` are exact totals, not a
    sample), plus a short TTL cache so a scrape inside the TTL skips both
    queries entirely. #14361: no per-request label is emitted — see
    `_generate_prometheus_metrics`.
    """
    metrics_text = await _get_prometheus_metrics_text(db)
    return Response(content=metrics_text, media_type="text/plain")
