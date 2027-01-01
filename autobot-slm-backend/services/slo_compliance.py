# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How well the recorded traces meet a service level objective (#752, #22160, #24112).

None always means that there is nothing to judge the SLO by, never "not met".
"""

from datetime import datetime, timedelta, timezone
from typing import Any, List, Literal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import PerformanceTrace, SLODefinition

SLOMetric = Literal["latency", "error_rate", "throughput", "availability"]
SLOUnit = Literal["ms", "s", "%", "rpm"]

# The units that the threshold of each metric can have.
SLO_UNITS: dict[SLOMetric, tuple[SLOUnit, ...]] = {
    "latency": ("ms", "s"),
    "error_rate": ("%",),
    "throughput": ("rpm",),
    "availability": ("%",),
}

#: The longest window a request may ask for. A stored window is cut to it: older rows took any number of days.
MAX_WINDOW_DAYS = 365


def _slo_condition(slo: SLODefinition) -> Any:
    """Which traces count for *slo*: the compliant ones, or the errors of an error rate."""
    if slo.metric_type == "latency":
        return PerformanceTrace.duration_ms <= slo.threshold_value * (1000 if slo.threshold_unit == "s" else 1)
    return PerformanceTrace.status == ("error" if slo.metric_type == "error_rate" else "ok")


def _window_start(slo: SLODefinition, now: datetime) -> datetime:
    """When the window of *slo* begins; a stored number of days that no date can go back by must not raise."""
    return now - timedelta(days=min(max(slo.window_days, 0), MAX_WINDOW_DAYS))


def _can_be_judged(slo: SLODefinition) -> bool:
    """Whether the stored threshold says something about its metric; older rows took any unit with any metric.

    The threshold of an availability is not used, so its unit does not matter.
    """
    return slo.metric_type == "availability" or slo.threshold_unit in SLO_UNITS.get(slo.metric_type, ())


async def _requests_per_minute(db: AsyncSession, node: List[Any], start: datetime, now: datetime) -> float | None:
    """The traces per minute since *start*, or since the first one ever when that is later; None without any."""
    first = (await db.execute(select(func.min(PerformanceTrace.created_at)).where(*node))).scalar_one()
    if first is None:
        return None
    if first.tzinfo is None:  # SQLite gives the stored UTC time back without its zone
        first = first.replace(tzinfo=timezone.utc)
    counted = select(func.count(PerformanceTrace.id)).where(PerformanceTrace.created_at >= start, *node)
    total = (await db.execute(counted)).scalar_one()
    return total / max((now - max(first, start)).total_seconds() / 60, 1.0)


async def slo_compliance(db: AsyncSession, slo: SLODefinition) -> float | None:
    """How well the traces of its window meet *slo*, in percent; None without traces. Counted in SQL.

    An error rate and a throughput hold or don't: 100 or 0.
    """
    if not _can_be_judged(slo):
        return None
    now = datetime.now(timezone.utc)
    start = _window_start(slo, now)
    node = [PerformanceTrace.source_node_id == slo.node_id] if slo.node_id else []
    if slo.metric_type == "throughput":
        rate = await _requests_per_minute(db, node, start, now)
        return None if rate is None else 100.0 * (rate >= slo.threshold_value)
    query = select(func.count(PerformanceTrace.id), func.sum(case((_slo_condition(slo), 1), else_=0)))
    total, counted = (await db.execute(query.where(PerformanceTrace.created_at >= start, *node))).one()
    if not total:
        return None
    percent = int(counted) / total * 100
    if slo.metric_type == "error_rate":
        return 100.0 if percent <= slo.threshold_value else 0.0
    return percent


async def measure_slos(db: AsyncSession, slos: List[SLODefinition]) -> List[tuple[SLODefinition, float]]:
    """The SLOs that have traces to judge them by, each with its compliance."""
    measured = [(slo, await slo_compliance(db, slo)) for slo in slos]
    return [(slo, percent) for slo, percent in measured if percent is not None]
