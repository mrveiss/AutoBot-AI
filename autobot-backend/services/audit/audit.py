# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Canonical audit service -- the one write and read path for every audit record.

#6475 opened with three audit stores and closed with them still live; by #17225
there were eight. Every one now funnels here (docs/developer/AUDIT_SYSTEMS.md):

* ``services/audit/audit_log.py``, ``services/event_log.py`` and
  ``knowledge/audit_log.py`` are retired (D2); their vocabularies live in
  ``taxonomy.py`` and their callers use the helpers below.
* ``services/audit_logger.audit_log()`` is an adapter onto :func:`record` (D3).
* ``SecurityLayer.audit_log`` routes through :func:`emit_security` (D6).
* Retention comes from one table, ``retention.py`` (D5).

Every producer -- ``emit``, ``emit_security``, ``emit_compliance``,
``emit_knowledge``, ``audit_record`` -- reaches :func:`record`.
"""

import asyncio
import concurrent.futures
import threading
import time
from typing import Any, Dict, List

import services.audit.store as store
from autobot_shared.async_compat import (
    fire_and_forget_threadsafe,
    pending_background_tasks,
    prune_closed_loop_dispatches,
)
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger

# Audit drops use the audit recorder, not record_message_dropped: they are write failures, not websocket deliveries.
from autobot_shared.monitoring.metrics.audit import record_audit_write_failure_safely
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_write import run_redis_write
from services.audit.projection import write_event
from services.audit.purge import PurgeResult, purge_expired
from services.audit.taxonomy import (  # noqa: F401 -- re-exported vocabulary
    AuditAction,
    AuditCategory,
    AuditEvent,
    AuditEventType,
    AuditFilter,
    ComplianceEventType,
    action_name,
    event_from_dict,
)

logger = get_logger(__name__)

#: Seconds a durable audit insert (``record_committed``) may take before the write counts as failed.
AUDIT_DURABLE_TIMEOUT_SECONDS = env_float_clamped(
    "AUTOBOT_AUDIT_DURABLE_TIMEOUT_SECONDS", 5.0, 0.1, 60.0, positive_finite=True
)

#: Name every background audit write carries (``run_redis_write(..., label=...)``); :func:`drain` finds them by it.
AUDIT_TASK_NAME = "audit"

#: The serving loop, captured the first time a record is made on it, so a
#: producer on a thread with no loop of its own can hand its write over.
_LOOP: asyncio.AbstractEventLoop | None = None


# ---------------------------------------------------------------------------
# Write path
# ---------------------------------------------------------------------------


def _failure_detail(exc: Exception) -> str:
    """The exception class, plus the missing module's name when an import failed (#22188)."""
    missing = exc.name if isinstance(exc, ImportError) else None
    return f"{type(exc).__name__} ({missing})" if missing else type(exc).__name__


async def _analyse_for_threats(event: AuditEvent) -> None:
    """Hand one audit event to the threat detection engine (#13562).

    Imported inside the function on purpose. The engine's module imports
    scikit-learn at top level, so a module-scope import here would make the
    audit bus — which every router touches — fail to import wherever
    scikit-learn is absent.
    """
    try:
        from security.enterprise.threat_detection.ingest import analyze_audit_event

        await analyze_audit_event(event.to_dict())
    except Exception as exc:  # noqa: BLE001 — the audit write must survive it
        logger.error("Threat analysis could not run for %s: %s", event.action, _failure_detail(exc))


async def record(event: AuditEvent) -> bool:
    """Persist one audit event: the ``audit_logs`` row first, then the Redis projection.

    Returns whether the durable row was written, for a caller that must not act without one (#20026).

    #13562: this is also where the bus feeds ``ThreatDetectionEngine``. Analysis
    runs BEFORE the write and never depends on it: a detector that only sees the
    events storage accepted is blindest exactly when the platform is degraded.
    The projection is written even when the row is refused, so the event is not
    lost outright -- the loss of the durable copy is logged and counted.
    """
    _remember_loop()
    await _analyse_for_threats(event)
    written = await _persist(event)
    await _project_safely(event)
    return written


async def _project_safely(event: AuditEvent) -> None:
    """:func:`_project` that never fails a committed write: a Redis outage is logged and counted (#19860)."""
    try:
        await _project(event)
    except Exception as exc:  # noqa: BLE001 -- the durable row is already committed; the projection is rebuildable
        logger.error("audit: projection failed for %s after the row was written: %s", event.action, type(exc).__name__)
        record_audit_write_failure_safely(event.action, "projection:" + type(exc).__name__)


async def _after_commit(event: AuditEvent) -> None:
    """The analysis and the Redis projection of an event whose row is already committed (off the request)."""
    await _analyse_for_threats(event)
    await _project_safely(event)


async def record_committed(event: AuditEvent) -> bool:
    """Commit one audit row, awaited and bounded, and return whether it was written (#19860).

    For a caller that must not act without the row. Only the ``audit_logs`` insert is awaited, under
    ``AUDIT_DURABLE_TIMEOUT_SECONDS`` (a timeout is a failed write, logged and counted); the threat
    analysis and the Redis projection run in the background afterwards, so neither a slow detector
    nor a Redis outage holds the request or turns a committed row into a failure.
    """
    _remember_loop()
    try:
        written = await asyncio.wait_for(_persist(event), timeout=AUDIT_DURABLE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.error("audit: durable write of %s timed out after %ss", event.action, AUDIT_DURABLE_TIMEOUT_SECONDS)
        record_audit_write_failure_safely(event.action, "timeout")
        return False
    run_redis_write(_after_commit(event), label=AUDIT_TASK_NAME)
    return written


async def _persist(event: AuditEvent) -> bool:
    try:
        await store.insert_event(event)
        return True
    except Exception as exc:  # noqa: BLE001 -- counted below; an audit write must not raise
        logger.error("audit: system-of-record write failed for %s: %s", event.action, type(exc).__name__)
        record_audit_write_failure_safely(event.action, type(exc).__name__)
        return False


async def _project(event: AuditEvent) -> None:
    redis = await get_async_redis_client(database="main")
    if redis is None:
        logger.warning("audit: Redis unavailable, projection skipped: %s/%s", event.category.value, event.action)
        record_audit_write_failure_safely(event.action, "projection:redis_unavailable")
        return
    await write_event(redis, event)


def _remember_loop() -> asyncio.AbstractEventLoop | None:
    """The loop running in this thread, remembered for producers on other threads."""
    global _LOOP
    try:
        _LOOP = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return _LOOP


#: Writes handed over from a thread with no loop of its own, with the loop each runs on. The helper that
#: hands them over keeps only a bare future, and the loop's task for one carries no audit name, so
#: :func:`drain` and the testkit hook would otherwise never see it (#23031).
_CROSS_THREAD_WRITES: dict["concurrent.futures.Future[Any]", asyncio.AbstractEventLoop] = {}
_CROSS_THREAD_LOCK = threading.Lock()


def _track_cross_thread(future: "concurrent.futures.Future[Any]", loop: asyncio.AbstractEventLoop) -> None:
    """Register *future* until it is done; the callback runs at once if it already is."""
    prune_closed_loop_dispatches(_CROSS_THREAD_WRITES, _CROSS_THREAD_LOCK)
    with _CROSS_THREAD_LOCK:
        _CROSS_THREAD_WRITES[future] = loop

    def _forget(done: "concurrent.futures.Future[Any]") -> None:
        with _CROSS_THREAD_LOCK:
            _CROSS_THREAD_WRITES.pop(done, None)

    future.add_done_callback(_forget)


def _hand_to_loop(event: AuditEvent) -> bool:
    """Hand the write to the remembered serving loop from a thread without one."""
    loop = _LOOP
    future = fire_and_forget_threadsafe(record(event), name=AUDIT_TASK_NAME, loop=loop)
    if future is None or loop is None:
        return False
    _track_cross_thread(future, loop)
    return True


def pending_audit_loops() -> set[asyncio.AbstractEventLoop]:
    """Loops that own an in-flight audit write, background or handed over from another thread."""
    loops = {t.get_loop() for t in pending_background_tasks() if t.get_name() == AUDIT_TASK_NAME and not t.done()}
    prune_closed_loop_dispatches(_CROSS_THREAD_WRITES, _CROSS_THREAD_LOCK)
    with _CROSS_THREAD_LOCK:
        loops.update(loop for future, loop in _CROSS_THREAD_WRITES.items() if not future.done())
    return loops


def pending_cross_thread_write_futures() -> frozenset["concurrent.futures.Future[Any]"]:
    """The handed-over writes still unfinished, by identity (the leak guard cannot see these tasks)."""
    prune_closed_loop_dispatches(_CROSS_THREAD_WRITES, _CROSS_THREAD_LOCK)
    with _CROSS_THREAD_LOCK:
        return frozenset(future for future in _CROSS_THREAD_WRITES if not future.done())


def pending_cross_thread_writes() -> int:
    """How many handed-over writes are still unfinished."""
    return len(pending_cross_thread_write_futures())


def emit(event: AuditEvent) -> bool:
    """Schedule :func:`record` without waiting; safe from any thread.

    Returns ``False`` only when nothing could be scheduled -- a thread with no
    running loop before any loop was seen -- which is logged at ERROR. A sync
    FastAPI handler or a worker thread hands the write to the serving loop.

    #17225: this name used to be redefined further down as a ``ComplianceEventType``
    bridge, so ``emit(AuditEvent(...))`` -- the call every direct producer made
    -- was recorded as a COMPLIANCE event whose action was the event's repr.
    """
    if _remember_loop() is None:
        return _hand_to_loop(event)
    run_redis_write(record(event), label=AUDIT_TASK_NAME)
    return True


def _pending_writes(loop: asyncio.AbstractEventLoop) -> list["asyncio.Future[Any]"]:
    """Audit writes still in flight on *loop* (background or cross-thread), never the task that is asking."""
    me = asyncio.current_task()
    writes: list[asyncio.Future[Any]] = [
        task
        for task in pending_background_tasks()
        if task.get_name() == AUDIT_TASK_NAME and not task.done() and task.get_loop() is loop and task is not me
    ]
    with _CROSS_THREAD_LOCK:
        handed = [f for f, owner in _CROSS_THREAD_WRITES.items() if owner is loop and not f.done()]
    return writes + [asyncio.wrap_future(f, loop=loop) for f in handed]


async def drain(timeout: float = AUDIT_DURABLE_TIMEOUT_SECONDS) -> None:
    """Wait until the background audit writes started on the running loop have finished (#23031).

    :func:`emit` and :func:`record_committed` return before the Redis projection and the threat
    analysis land, so a caller that must not leave work behind -- a test that exercises audited
    code (the testkit hook), and the shutdown flush once wired (tracked in #23031) -- awaits this.
    Writes started while draining are awaited too. It never
    raises and never cancels: a write's own failure is already logged and counted by :func:`record`,
    and one still running after *timeout* seconds is left to run.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while (pending := _pending_writes(loop)) and (left := deadline - loop.time()) > 0:
        await asyncio.wait(pending, timeout=left)


# ---------------------------------------------------------------------------
# Read path
# ---------------------------------------------------------------------------


class AuditStoreUnavailable(RuntimeError):
    """The audit trail could not be read -- distinct from "nothing was recorded"."""


async def query_filtered(flt: AuditFilter, limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
    """Every event matching *flt*, newest first, paginated, from the system of record.

    Raises :class:`AuditStoreUnavailable` when the store cannot be reached: an
    unreadable audit trail must never read as an empty one (#13258).
    """
    try:
        return await store.select_events(flt, limit, offset)
    except Exception as exc:  # noqa: BLE001 -- re-raised as the one "cannot read" signal
        raise AuditStoreUnavailable(f"the audit trail cannot be read: {type(exc).__name__}") from exc


async def count_by_field(flt: AuditFilter, field: str, limit: int | None = None) -> Dict[str, int]:
    """Events matching *flt* counted per ``outcome``, ``action`` or ``actor``, by the system of record (#21513).

    Raises :class:`AuditStoreUnavailable` like :func:`query_filtered`: no count is not a count of zero.
    """
    try:
        return await store.count_grouped(flt, field, limit)
    except Exception as exc:  # noqa: BLE001 -- re-raised as the one "cannot read" signal
        raise AuditStoreUnavailable(f"the audit trail cannot be read: {type(exc).__name__}") from exc


async def query(
    category: AuditCategory | None = None,
    actor_id: str | None = None,
    action: str | None = None,
    from_ts: float | None = None,
    to_ts: float | None = None,
    limit: int = 100,
    offset: int = 0,
    chain_seq: int | None = None,
) -> List[Dict[str, Any]]:
    """Query audit events; "everything for user U in window W" is ``query(actor_id=U, ...)``."""
    flt = AuditFilter(
        category=category, actor_id=actor_id, action=action, from_ts=from_ts, to_ts=to_ts, chain_seq=chain_seq
    )
    return await query_filtered(flt, limit=limit, offset=offset)


async def query_events(
    user_id: str | None = None,
    event_type: str | None = None,
    from_ts: float | None = None,
    to_ts: float | None = None,
    limit: int = 100,
    offset: int = 0,
    chain_seq: int | None = None,
) -> List[Dict[str, Any]]:
    """Compliance events (the admin event-log view; was ``services.event_log.query_events``).

    *chain_seq* asks for one entry of the hash chain by its number, whatever its category: a chain
    verification names entries of every category (#22006).
    """
    return await query(
        category=AuditCategory.COMPLIANCE if chain_seq is None else None,
        chain_seq=chain_seq,
        actor_id=user_id,
        action=event_type,
        from_ts=from_ts,
        to_ts=to_ts,
        limit=limit,
        offset=offset,
    )


async def count_since(from_ts: float) -> int | None:
    """Events recorded since *from_ts*; ``None`` when the store cannot be reached."""
    try:
        return await store.count_events(from_ts)
    except Exception as exc:  # noqa: BLE001 -- None is the "unreachable" answer
        logger.warning("audit: cannot count records: %s", type(exc).__name__)
        return None


async def rebuild_projection(from_ts: float, limit: int = 10_000) -> int:
    """Re-project up to *limit* rows recorded since *from_ts* from ``audit_logs`` into Redis."""
    redis = await get_async_redis_client(database="main")
    if redis is None:
        raise AuditStoreUnavailable("the projection cannot be rebuilt: Redis is unavailable")
    events = await store.select_events(AuditFilter(from_ts=from_ts), limit, 0)
    for event in events:
        await write_event(redis, event_from_dict(event))
    return len(events)


async def apply_retention(cap_days: int | None = None, dry_run: bool = False) -> PurgeResult:
    """Apply the retention table to the Redis projection -- the one purge path (D5).

    The ``audit_logs`` rows are not purged here (see ``store.py``)."""
    redis = await get_async_redis_client(database="main")
    if redis is None:
        logger.warning("audit: Redis unavailable, retention not applied")
        # No event here, so the constant action "retention" keeps the label bounded.
        record_audit_write_failure_safely("retention", "redis_unavailable")
        return PurgeResult(errors=1)
    return await purge_expired(redis, time.time(), cap_days=cap_days, dry_run=dry_run)


# ---------------------------------------------------------------------------
# Category helpers -- the producers' entry points
# ---------------------------------------------------------------------------


def emit_compliance(
    action: Any,
    actor_id: str | None,
    *,
    resource_type: str | None = None,
    resource_id: str | None = None,
    metadata: Dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> bool:
    """Record a COMPLIANCE event; *action* may be a ``ComplianceEventType`` or a string."""
    return emit(
        AuditEvent(
            category=AuditCategory.COMPLIANCE,
            action=action_name(action),
            actor_id=actor_id or "system",
            resource_type=resource_type,
            resource_id=resource_id,
            metadata=metadata or {},
            ip_address=ip_address,
        )
    )


def emit_security(
    action: Any,
    actor_id: str,
    *,
    resource_type: str | None = None,
    resource_id: str | None = None,
    metadata: Dict[str, Any] | None = None,
    ip_address: str | None = None,
    session_id: str | None = None,
    outcome: str = "success",
) -> bool:
    """Record a SECURITY event; *action* may be an ``AuditAction`` or a string."""
    return emit(
        AuditEvent(
            category=AuditCategory.SECURITY,
            action=action_name(action),
            actor_id=actor_id,
            resource_type=resource_type,
            resource_id=resource_id,
            metadata=metadata or {},
            ip_address=ip_address,
            session_id=session_id,
            outcome=outcome,
        )
    )


async def emit_knowledge(
    action: Any,
    actor_id: str,
    *,
    resource_type: str | None = None,
    resource_id: str | None = None,
    metadata: Dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> None:
    """Record a KNOWLEDGE event and wait for it; *action* may be an ``AuditEventType``."""
    await record(
        AuditEvent(
            category=AuditCategory.KNOWLEDGE,
            action=action_name(action),
            actor_id=actor_id,
            resource_type=resource_type,
            resource_id=resource_id,
            metadata=metadata or {},
            ip_address=ip_address,
        )
    )


def audit_record(
    user_id: str,
    action: Any,
    resource_type: str | None = None,
    resource_id: str | None = None,
    metadata: Dict[str, Any] | None = None,
    ip_address: str | None = None,
    session_id: str | None = None,
    outcome: str = "success",
) -> None:
    """Positional-signature form of :func:`emit_security` (was ``audit_log.audit_record``)."""
    emit_security(
        action,
        user_id,
        resource_type=resource_type,
        resource_id=resource_id,
        metadata=metadata,
        ip_address=ip_address,
        session_id=session_id,
        outcome=outcome,
    )
