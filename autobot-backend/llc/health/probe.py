# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC system health probe — heartbeat scheduler uptime, lag, and budget alert metrics (GH#8259).

Registered under probe name ``llc`` and integrated into ``GET /api/health/full``
via the standard :func:`api.system_health.register_health_probe` decorator.

All reads are from Redis or small DB aggregates.  The probe is read-only and
designed to complete well under 500 ms.

Status semantics:
  ok        — all systems nominal
  degraded  — at least one agent overdue by > 2× interval, or budget warnings present
  critical  — scheduler not running, or any agent overdue by > 3× interval
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi import Request
from sqlalchemy import func, select, text

from api.system_health import ComponentHealth, KnownProbes, register_health_probe
from autobot_shared.redis_client import get_async_redis_client
from models.approval import Approval
from user_management.database import get_async_session_factory

from ..models.budget import BUDGET_EXHAUSTED_SQL
from ..models.enums import ApprovalStatus
from .heartbeat_tick import LAST_TICK_KEY

# LLCHeartbeatScheduler import is lazy (inside _collect_metrics) to avoid circular-import
# chains when the probe module is loaded in test environments.

logger = logging.getLogger(__name__)

_PROBE_NAME = KnownProbes.LLC

# Overdue thresholds — used for status escalation
_DEFAULT_CRON_INTERVAL_SECONDS = 3600  # fallback when cron can't be evaluated
_DEGRADED_MULTIPLIER = 2.0
_CRITICAL_MULTIPLIER = 3.0

# Budget warning threshold (matches BudgetWatchdog._SOFT_THRESHOLD). Decimal, not float: it is bound to a
# CAST AS NUMERIC, and a float 0.80 makes an exactly-80% row (800/1000) miss the >= comparison.
_BUDGET_WARNING_RATIO = Decimal("0.80")

# Pending approval staleness threshold
_APPROVAL_CRITICAL_MINUTES = 5


@register_health_probe(_PROBE_NAME)
async def probe_llc(request: Request | None = None) -> ComponentHealth:
    """Aggregate LLC health probe covering scheduler, heartbeat lag, and budget metrics."""
    start = time.monotonic()

    try:
        metrics = await _collect_metrics(request)
        status = _compute_status(metrics)
        latency_ms = (time.monotonic() - start) * 1000
        return ComponentHealth(
            name=_PROBE_NAME,
            status=status,
            data=metrics,
            latency_ms=round(latency_ms, 1),
        )
    except Exception as exc:
        logger.exception("LLC health probe failed")
        latency_ms = (time.monotonic() - start) * 1000
        return ComponentHealth(
            name=_PROBE_NAME,
            status="down",
            # #14126: type only. `/api/system/health` is public, so an
            # exception message here is reachable unauthenticated; the full
            # message is logged instead. Matches every other probe.
            detail=f"probe error: {type(exc).__name__}",
            latency_ms=round(latency_ms, 1),
        )


def heartbeat_scheduler_running() -> bool:
    """Whether the process-wide LLC heartbeat scheduler is running (shared by the probe and ``/api/health``)."""
    from ..scheduler.heartbeat_scheduler import get_heartbeat_scheduler

    return _is_scheduler_running(get_heartbeat_scheduler())


async def _collect_metrics(request: Request | None = None) -> dict:
    scheduler_running = heartbeat_scheduler_running()
    liveness_monitor_wired, liveness_monitor_running = _app_state_scheduler_state(request, "llc_liveness_monitor")
    session_checkpointer_wired, session_checkpointer_running = _app_state_scheduler_state(
        request, "llc_session_checkpointer"
    )
    session_recovery_available = await _session_recovery_available()
    scheduler_last_tick_age_seconds = await _scheduler_tick_age()
    agents_overdue_degraded, agents_overdue_critical = await _count_overdue_agents()
    budget_warning_companies, budget_exhausted_companies = await _budget_counts()
    pending_approvals_critical = await _pending_approvals_critical()
    agents_missing_instructions = await _count_agents_missing_instructions()

    return {
        "heartbeat_scheduler_running": scheduler_running,
        "liveness_monitor_wired": liveness_monitor_wired,
        "liveness_monitor_running": liveness_monitor_running,
        "session_checkpointer_wired": session_checkpointer_wired,
        "session_checkpointer_running": session_checkpointer_running,
        "session_recovery_available": session_recovery_available,
        "scheduler_last_tick_age_seconds": scheduler_last_tick_age_seconds,
        "agents_overdue_degraded": agents_overdue_degraded,
        "agents_overdue_critical": agents_overdue_critical,
        "budget_warning_companies": budget_warning_companies,
        "budget_exhausted_companies": budget_exhausted_companies,
        "pending_approvals_critical": pending_approvals_critical,
        "agents_missing_instructions": agents_missing_instructions,
    }


def _compute_status(metrics: dict) -> str:
    # ComponentHealth HealthStatus: "ok" | "degraded" | "down"
    # Issue #8259 calls for "critical" (scheduler down, overdue > 3× interval) → mapped to "down"
    if not metrics["heartbeat_scheduler_running"]:
        return "down"
    if metrics["agents_overdue_critical"] > 0:
        return "down"
    # Issue #13331: `liveness_monitor_running`/`session_checkpointer_running`
    # are only True when `_app_state_scheduler_state` found the attribute
    # AND it is running — an unwired probe (attribute never set) already
    # reports `running=False` here, same as wired but stopped, so it already
    # falls into this "degraded" bucket below with no extra branch needed.
    # This matches api/system_health.py's probe_app_state(): a missing
    # attribute is "degraded", not "down" — a request-less internal caller
    # or a not-yet-finished lifespan startup window must not drag the whole
    # aggregate to "down". `*_wired` stays in `data` purely as a diagnostic
    # (was it never wired, or did it start and stop?) — it does not change
    # severity on its own.
    if (
        metrics["agents_overdue_degraded"] > 0
        or metrics["budget_exhausted_companies"] > 0
        or not metrics["liveness_monitor_running"]
        or not metrics["session_checkpointer_running"]
        or metrics["pending_approvals_critical"] > 0
        or metrics["budget_warning_companies"] > 0
        or metrics.get("agents_missing_instructions", 0) > 0
    ):
        return "degraded"
    return "ok"


def _is_scheduler_running(scheduler: object) -> bool:
    """Check whether the LLCHeartbeatScheduler background task is alive."""
    return bool(getattr(scheduler, "is_running", False))


def _app_state_scheduler_state(request: Request | None, attr: str) -> tuple[bool, bool]:
    """Return ``(wired, running)`` for a poll-loop scheduler singleton kept on ``app.state``.

    Issue #13331: the probe used to build its own private ``lazy_singleton``
    instances of ``LivenessMonitor``/``SessionCheckpointer`` — objects
    entirely disconnected from the ones ``initialization/lifespan.py``
    actually starts and stores on ``app.state``. Those private instances were
    never started, so the probe permanently reported them as not running,
    regardless of the real component's health.

    ``wired=False`` means ``app.state`` never got the attribute at all —
    lifespan never ran (or hasn't reached this init step yet — see
    initialization/lifespan.py's background phase-2 ordering), or this probe
    call has no request context — distinct from ``wired=True, running=False``
    (lifespan set the attribute — possibly to ``None`` after a caught startup
    failure — but the component is not currently running). Conflating the
    two was the original bug: a probe that cannot tell "never wired" from
    "wired but stopped" reports the same verdict for both. ``running`` is
    ``False`` in both cases — see ``_compute_status`` for why that alone is
    enough to drive severity, and why ``wired`` is reported in ``data`` as a
    diagnostic only, not as its own severity input.
    """
    if request is None or request.app is None or not hasattr(request.app.state, attr):
        return False, False
    instance = getattr(request.app.state, attr)
    if instance is None:
        return True, False
    return True, bool(getattr(instance, "is_running", False))


async def _session_recovery_available() -> bool:
    """Return True if at least one ``llc:session:checkpoint:*`` key exists in Redis."""
    redis = await get_async_redis_client()
    if redis is None:
        return False
    try:
        cursor, keys = await redis.scan(cursor=0, match="llc:session:checkpoint:*", count=1)
        return len(keys) > 0
    except Exception:
        logger.debug("_session_recovery_available check failed", exc_info=True)
        return False


async def _scheduler_tick_age() -> float | None:
    """Return seconds since the heartbeat scheduler last polled the sorted set.

    The scheduler stores a ``LAST_TICK_KEY`` key (epoch float) in Redis
    each poll cycle.  If the key is absent, return None.
    """
    redis = await get_async_redis_client()
    if redis is None:
        return None
    try:
        raw = await redis.get(LAST_TICK_KEY)
        if raw is None:
            return None
        last_tick = float(raw)
        return round(time.time() - last_tick, 1)
    except Exception:
        logger.debug("Could not read %s", LAST_TICK_KEY, exc_info=True)
        return None


# #22824: the "used up" predicate is defined once, beside the model's enforcement helpers (llc.models.budget).
_BUDGET_EXHAUSTED_PREDICATE = BUDGET_EXHAUSTED_SQL

# Mode-aware warning ratio: tokens when in tokens mode with a token limit, dollars otherwise (same CASE shape).
_BUDGET_WARNING_PREDICATE = """(CASE WHEN b.budget_mode = 'tokens' AND b.token_limit IS NOT NULL
                     THEN b.tokens_spent >= b.token_limit * CAST(:warning_ratio AS NUMERIC)
                     ELSE b.budget_spent >= b.budget_limit * CAST(:warning_ratio AS NUMERIC) END)"""

# An agent that is paused, or whose per-agent budget is used up, stops running by design, so its stale heartbeat
# is expected -- the used-up budget is graded once, via ``budget_exhausted_companies`` (same predicate).
_OVERDUE_AGENTS_SQL = f"""
    SELECT
        COUNT(*) FILTER (
            WHERE EXTRACT(EPOCH FROM (NOW() - n.last_heartbeat_at)) > :degraded_threshold
              AND EXTRACT(EPOCH FROM (NOW() - n.last_heartbeat_at)) <= :critical_threshold
        ) AS degraded_count,
        COUNT(*) FILTER (
            WHERE EXTRACT(EPOCH FROM (NOW() - n.last_heartbeat_at)) > :critical_threshold
        ) AS critical_count
    FROM agent_org_nodes n
    WHERE n.heartbeat_enabled = true
      AND n.heartbeat_cron IS NOT NULL
      AND n.last_heartbeat_at IS NOT NULL
      AND n.status <> 'paused'
      AND NOT EXISTS (
          SELECT 1 FROM llc_agent_budgets b
          WHERE b.agent_id = n.agent_id
            AND b.company_id = CAST(n.company_id AS TEXT)
            AND {_BUDGET_EXHAUSTED_PREDICATE}
      )
"""  # nosec B608 -- only module-level SQL constants are interpolated

_BUDGET_COUNTS_SQL = f"""
    SELECT
        COUNT(*) FILTER (
            WHERE NOT {_BUDGET_EXHAUSTED_PREDICATE}
              AND {_BUDGET_WARNING_PREDICATE}
        ) AS warning,
        COUNT(*) FILTER (WHERE {_BUDGET_EXHAUSTED_PREDICATE}) AS exhausted
    FROM llc_agent_budgets b
"""  # nosec B608 -- only module-level SQL constants are interpolated


async def _count_overdue_agents() -> tuple[int, int]:
    """Return (degraded_count, critical_count) of running agents with stale heartbeats.

    Paused, heartbeat-disabled and budget-blocked agents are excluded (#22824).
    degraded = lag > _DEGRADED_MULTIPLIER * _DEFAULT_CRON_INTERVAL_SECONDS
               and lag <= _CRITICAL_MULTIPLIER * _DEFAULT_CRON_INTERVAL_SECONDS
    critical = lag > _CRITICAL_MULTIPLIER * _DEFAULT_CRON_INTERVAL_SECONDS
    Falls back to (0, 0) on any error to prevent the probe from crashing.
    """
    try:
        factory = get_async_session_factory()
        async with factory() as session:
            result = await session.execute(
                text(_OVERDUE_AGENTS_SQL).bindparams(
                    degraded_threshold=_DEGRADED_MULTIPLIER * _DEFAULT_CRON_INTERVAL_SECONDS,
                    critical_threshold=_CRITICAL_MULTIPLIER * _DEFAULT_CRON_INTERVAL_SECONDS,
                )
            )
            row = result.fetchone()
            return (int(row[0]), int(row[1])) if row else (0, 0)
    except Exception:
        logger.debug("Could not query overdue agents", exc_info=True)
        return 0, 0


async def _budget_counts() -> tuple[int, int]:
    """Return (warning_company_count, exhausted_company_count).

    exhausted = the shared mode-aware predicate (dollars, or tokens when a token limit is set)
    warning  = mode-aware utilisation >= 80% (tokens or dollars), and not exhausted
    """
    try:
        factory = get_async_session_factory()
        async with factory() as session:
            result = await session.execute(text(_BUDGET_COUNTS_SQL).bindparams(warning_ratio=_BUDGET_WARNING_RATIO))
            row = result.fetchone()
            return (int(row[0]), int(row[1])) if row else (0, 0)
    except Exception:
        logger.debug("Could not query budget counts", exc_info=True)
        return 0, 0


async def _pending_approvals_critical() -> int:
    """Count PENDING company-scoped (LLC board) approvals open for more than 5 minutes (#17043)."""
    cutoff = datetime.now(tz=timezone.utc) - timedelta(minutes=_APPROVAL_CRITICAL_MINUTES)
    try:
        factory = get_async_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(func.count()).where(
                    Approval.company_id.is_not(None),
                    Approval.status == ApprovalStatus.PENDING.value,
                    Approval.created_at <= cutoff,
                )
            )
            return int(result.scalar_one_or_none() or 0)
    except Exception:
        logger.debug("Could not query pending approvals", exc_info=True)
        return 0


async def _count_agents_missing_instructions() -> int:
    """Count heartbeat-enabled claude_code agents whose AGENTS.md is missing on disk (GH#8486).

    An agent running without an instructions file has no role definition or
    safety constraints — discovered in production on Paperclip (GH#8486, item 3).
    The probe flags these agents as degraded so operators can repair them via
    ``doctor --repair``.

    Returns the count of affected agents.  Falls back to 0 on any error so
    the probe does not crash when the column does not yet exist (pre-migration
    environments).
    """
    import os

    try:
        factory = get_async_session_factory()
        async with factory() as session:
            result = await session.execute(text("""
                    SELECT agent_id, instructions_file_path
                    FROM agent_org_nodes
                    WHERE heartbeat_enabled = true
                      AND adapter_type = 'claude_code'
                """))
            rows = result.fetchall()

        missing = 0
        for row in rows:
            path = row[1]  # instructions_file_path
            if not path or not os.path.isfile(path):
                missing += 1
        return missing
    except Exception:
        logger.debug("Could not query agents missing instructions", exc_info=True)
        return 0
