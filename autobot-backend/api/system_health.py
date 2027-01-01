# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Canonical health-probe registry — single source of truth for /api/system/health.

Issue #3333 / #6902: 45 scattered per-module ``/health`` route definitions were
consolidated behind one aggregator (Phase 1–3, PR #6870) and then deleted (Phase 4,
PR #6902). Modules register a probe via :func:`register_health_probe`; the aggregator
at ``api/system.py`` runs every registered probe in parallel and merges their statuses
into a single ``SystemHealth`` response.

Probes MUST be async, accept an optional ``Request`` (so they can reach
``request.app.state``), and return :class:`ComponentHealth`. Probes that raise
are recorded as ``status="down"``, and those that time out as ``"degraded"`` —
they MUST NOT crash the aggregator.
"""

from __future__ import annotations

import asyncio
import enum
import inspect
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal

from fastapi import Request
from pydantic import BaseModel

from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import is_peek, peek_last_error

logger = get_logger(__name__)


class KnownProbes(str, enum.Enum):
    """Canonical probe-name constants — single source of truth.

    Issue #6917: both backend probes and frontend callers previously
    hardcoded probe name strings independently. Using this enum at
    registration time makes a typo an immediate ImportError/AttributeError
    rather than a silent runtime fallback.

    Frontend code should import these values via the OpenAPI schema or
    reference this file's docstring when adding a new frontend caller.
    """

    BATCH_JOBS = "batch_jobs"
    LONG_RUNNING = "long_running"
    KNOWLEDGE = "knowledge"
    ERROR_RESILIENCE = "error_resilience"
    INTELLIGENT_AGENT = "intelligent_agent"
    LLC = "llc"
    PRICING = "pricing"  # GH#6480
    CONTENT_REACH = "content_reach"  # #10932
    SLM_LINK = "slm_link"  # #12781
    SANDBOX = "sandbox"  # #14872
    SECRETS_STORE = "secrets_store"  # #14126
    EMBEDDING_MODEL = "embedding_model"  # #18834
    VERIFIER_MODEL = "verifier_model"  # #21844
    FIRST_ADMIN_LINK = "first_admin_link"  # #10200
    CONFIG_LAYERS = "config_layers"  # #18843
    USERS_DATABASE = "users_database"  # #23431
    OCR = "ocr"  # #14511
    SPEECH_OUTPUT = "speech_output"  # #19866


# Per-probe timeout, so a slow component cannot hold the aggregator hostage. A probe
# past it becomes ``status="degraded"``: slow is all that is known, and on a busy host one
# slow probe read as the whole system being down (#20483).
_PROBE_TIMEOUT_S = 2.0

# Public alias so other health/status endpoints bound their dependency calls
# with the SAME budget instead of inventing their own (#12751). Note the #6918
# caveat: asyncio.wait_for only cancels at await points, so a probe that blocks
# the event loop synchronously still overruns this.
HEALTH_PROBE_TIMEOUT_S = _PROBE_TIMEOUT_S

# Issue #12459: "ok"/"degraded"/"down" alone cannot express an EXPECTED
# absence (single-node topology, dev-only tooling intentionally off,
# lazy singleton not yet touched). Forcing those into "degraded"/"down"
# trains operators to ignore a noisy health page and can mask a real
# failure. Two additional states are excluded from the aggregate rollup
# (see ``_aggregate_status``) but are still visible per-component:
#   not_applicable — the check genuinely does not apply here (single-node
#                    multi-VM config, a dev-only feature intentionally off).
#   idle           — a lazy singleton that will initialize on first use;
#                    "not yet used" is not a failure.
HealthStatus = Literal["ok", "degraded", "down", "not_applicable", "idle"]


class ComponentHealth(BaseModel):
    """Per-component result returned by a probe."""

    name: str
    status: HealthStatus
    detail: str | None = None
    latency_ms: float | None = None
    data: dict | None = None


class SystemHealth(BaseModel):
    """Aggregated system health — worst-of-components rollup."""

    status: HealthStatus
    components: list[ComponentHealth]
    timestamp: datetime


ProbeFn = Callable[[Request | None], Awaitable[ComponentHealth]]

_PROBES: dict[str, ProbeFn] = {}


def register_health_probe(name: str) -> Callable[[ProbeFn], ProbeFn]:
    """Decorator: register an async health probe under ``name``.

    Re-registering the same name overwrites and logs a warning — the
    rightmost import wins. This avoids duplicate-registration crashes when a
    module is reloaded (e.g. tests).

    #6918: rejects sync probes at registration time. ``_run_probe`` enforces
    ``_PROBE_TIMEOUT_S`` via ``asyncio.wait_for``, but ``wait_for`` only
    cancels at ``await`` points — a sync probe that blocks the event loop
    (e.g. ``time.sleep``, sync ``redis.ping``) holds the aggregator past the
    timeout. The aggregator's documented invariant ("a slow component
    cannot hold the aggregator hostage") is only true when every probe is
    properly async. Catch the obvious case at registration; this shifts a
    silent-prod-hang into an immediate import-time TypeError.
    """

    def _decorate(fn: ProbeFn) -> ProbeFn:
        if not inspect.iscoroutinefunction(fn):
            raise TypeError(
                f"register_health_probe({name!r}): probe must be `async def` — "
                f"sync probes block the event loop and cannot be cancelled by "
                f"the {_PROBE_TIMEOUT_S}s timeout. See #6918."
            )
        if name in _PROBES:
            logger.warning("register_health_probe: %r already registered, overwriting", name)
        _PROBES[name] = fn
        return fn

    return _decorate


async def _run_probe(name: str, fn: ProbeFn, request: Request | None) -> ComponentHealth:
    started = time.perf_counter()
    try:
        result = await asyncio.wait_for(fn(request), timeout=_PROBE_TIMEOUT_S)
    except asyncio.TimeoutError:
        return ComponentHealth(
            name=name,
            status="degraded",
            detail=f"probe timed out after {_PROBE_TIMEOUT_S}s",
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )
    except Exception as exc:
        logger.warning("Health probe %r raised %s: %s", name, type(exc).__name__, exc)
        # Issue #10460 added `str(exc)` here "so a down status is actionable",
        # on the stated premise that "this endpoint is admin-only — no info
        # leak". That premise is false: `GET /api/system/health` is public and
        # documents itself as such (api/system.py:450, "Public endpoint — no
        # auth required"). An arbitrary exception message from any registered
        # probe was therefore reachable unauthenticated — file paths, connection
        # strings, key ids, whatever the raising library happened to include.
        #
        # #14126: the type name only, matching what every individual probe
        # already does (api/knowledge.py:1639, api/memory.py:1366,
        # api/terminal.py:1006 and six more all emit
        # `f"probe error: {type(exc).__name__}"`). The full message is not lost:
        # it is logged one line above, where an operator who can read logs is
        # already authenticated.
        return ComponentHealth(
            name=name,
            status="down",
            detail=f"probe error: {type(exc).__name__}",
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )
    if result.latency_ms is None:
        result = result.model_copy(update={"latency_ms": round((time.perf_counter() - started) * 1000, 2)})
    return result


def _aggregate_status(components: list[ComponentHealth]) -> HealthStatus:
    # Issue #12459: "not_applicable" and "idle" are deliberately excluded from
    # both branches below — an expected-absent or not-yet-used component must
    # not drag a healthy single-node deployment's overall status down.
    if any(c.status == "down" for c in components):
        return "down"
    if any(c.status == "degraded" for c in components):
        return "degraded"
    return "ok"


async def collect_system_health(
    request: Request | None = None,
) -> SystemHealth:
    """Run every registered probe concurrently and return an aggregated result."""
    if not _PROBES:
        return SystemHealth(
            status="ok",
            components=[],
            timestamp=datetime.now(tz=timezone.utc),
        )
    tasks = [_run_probe(n, fn, request) for n, fn in _PROBES.items()]
    components = await asyncio.gather(*tasks)
    return SystemHealth(
        status=_aggregate_status(components),
        components=components,
        timestamp=datetime.now(tz=timezone.utc),
    )


def list_registered_probes() -> list[str]:
    """Return the names of every currently-registered probe (sorted)."""
    return sorted(_PROBES.keys())


def _reset_probes_for_testing() -> dict[str, ProbeFn]:
    """Clear the registry and return what it held. Test-only — DO NOT call in production code.

    Probes register as an import side effect of their own module, so clearing
    the registry is irreversible within a process: the decorator has already
    run and re-importing is a no-op. A test that cleared it and walked away
    therefore emptied the registry for every test that followed it in the same
    worker — which is how ``sandbox`` came to read as unregistered in one shard
    while passing everywhere else (#14518). Hand the previous mapping back so
    the caller can put it right; see ``_restore_probes_for_testing``.
    """
    previous = dict(_PROBES)
    _PROBES.clear()
    return previous


def _restore_probes_for_testing(previous: dict[str, ProbeFn]) -> None:
    """Put back a registry captured by ``_reset_probes_for_testing``. Test-only."""
    _PROBES.clear()
    _PROBES.update(previous)


# ----------------------------------------------------------------------------
# Composable probe helpers (Issue #6904)
# ----------------------------------------------------------------------------
#
# Inspecting the 38 probes registered after #6903 showed three patterns
# accounting for ~40% of all probe bodies:
#
#   1. **singleton-resolve** — peek (never build) a singleton, ok if built
#   2. **redis-ping**       — async-ping a named Redis database
#   3. **app-state-attr**   — verify ``request.app.state.X`` is initialized
#
# The factories below return a ``ProbeFn`` ready to pass to
# ``register_health_probe(name)``; the ``register_*_probe`` convenience
# wrappers do both in one line:
#
#   register_singleton_probe("vision", get_screen_analyzer.peek)
#   register_redis_probe("redis", database="main")
#   register_app_state_probe("memory", "memory_graph")
#
# Probes that need richer logic stay hand-written.


def _require_peek(probe_name: str, peek: Callable) -> None:
    """Reject anything that is not a marked, non-building, synchronous peek (#23426).

    A health probe runs under a 2 s ``wait_for`` that cancels the waiter and
    not the work, so a probe that BUILDS a singleton (a lazy getter) restarts
    the build on every poll.  Probes read state only.
    """
    if inspect.iscoroutinefunction(peek) or not is_peek(peek):
        raise TypeError(
            f"probe_singleton({probe_name!r}): pass `<getter>.peek` or "
            f"`peek_module_slot(...)` (a marked, non-building peek), not a getter — "
            f"a probe must never build the singleton. See #23426."
        )


def _unbuilt_health(probe_name: str, peek: Callable, data: dict | None) -> ComponentHealth:
    """Health for a peek that returned ``None``: ``degraded`` after a failed build, else ``idle``."""
    failed = peek_last_error(peek)
    if failed:
        return ComponentHealth(
            name=probe_name,
            status="degraded",
            detail=f"last build failed: {failed}",
            data=data,
        )
    return ComponentHealth(name=probe_name, status="idle", detail="not yet initialised", data=data)


def probe_singleton(
    probe_name: str,
    peek: Callable,
    *,
    data_callback: Callable[[Any], dict] | None = None,
) -> ProbeFn:
    """Build a probe that reads a singleton via ``peek`` and reports ok if built.

    ``peek`` MUST be a marked non-building peek (``get_x.peek`` from
    ``autobot_shared.singleton_factory`` or ``peek_module_slot(...)``); anything
    else raises ``TypeError`` at registration (#23426).  ``None`` means the
    singleton was never built: ``idle`` (excluded from the rollup, #12459), or
    ``degraded`` with the error class only when the last build failed.

    ``data_callback(instance)`` is called with the instance (or ``None`` when
    it is not built) and its return value is attached as ``data`` on the
    ``ComponentHealth`` — use this instead of hand-writing the probe when you
    need module-specific fields in ``probes[name].data`` (#6914).
    """
    _require_peek(probe_name, peek)

    async def _probe(request: Request | None = None) -> ComponentHealth:
        try:
            instance = peek()
            if instance is None:
                return _unbuilt_health(probe_name, peek, data_callback(None) if data_callback else None)
            return ComponentHealth(
                name=probe_name,
                status="ok",
                data=data_callback(instance) if data_callback else None,
            )
        except Exception as exc:
            return _error_health(probe_name, exc, data_callback)

    return _probe


def _error_health(probe_name: str, exc: Exception, data_callback: Callable[[Any], dict] | None) -> ComponentHealth:
    """``down`` with the exception class only; the message stays in the log (#14126)."""
    logger.warning("Health probe %r raised %s: %s", probe_name, type(exc).__name__, exc)
    return ComponentHealth(
        name=probe_name,
        status="down",
        detail=f"probe error: {type(exc).__name__}",
        data=data_callback(None) if data_callback else None,
    )


def probe_redis_db(
    probe_name: str,
    *,
    database: str = "main",
    data_callback: Callable[[bool], dict] | None = None,
) -> ProbeFn:
    """Build a probe that pings ``database`` via the async Redis client.

    Always uses ``await get_async_redis_client(...) + await client.ping()`` so
    no probe blocks the asyncio event loop (regression class fixed in PR #6870).

    ``data_callback(ok)`` is called with ``True`` when the ping succeeds and
    ``False`` otherwise; its return value is attached as ``data`` on the
    ``ComponentHealth`` — use this to include module-specific fields such as
    ``redis_connected`` without hand-writing the probe (#6914).
    """

    async def _probe(request: Request | None = None) -> ComponentHealth:
        try:
            from autobot_shared.redis_client import get_async_redis_client

            client = await get_async_redis_client(database=database)
            if client is None:
                return ComponentHealth(
                    name=probe_name,
                    status="down",
                    detail=f"redis client unavailable (database={database})",
                    data=data_callback(False) if data_callback else None,
                )
            ok = True
            try:
                await client.ping()
            except Exception:
                ok = False
            return ComponentHealth(
                name=probe_name,
                status="ok" if ok else "down",
                detail=None if ok else "redis ping failed",
                data=data_callback(ok) if data_callback else None,
            )
        except Exception as exc:
            return ComponentHealth(
                name=probe_name,
                status="down",
                detail=f"probe error: {type(exc).__name__}",
                data=data_callback(False) if data_callback else None,
            )

    return _probe


def probe_app_state(
    probe_name: str,
    attr: str,
    *,
    data_callback: Callable[[Any], dict] | None = None,
) -> ProbeFn:
    """Build a probe that checks ``request.app.state.<attr>`` is initialized.

    Returns ``degraded`` when the attribute is missing (e.g. internal callers
    without a request context) and ``down`` when it is explicitly ``None``.

    ``data_callback(value)`` is called with the attribute value (or ``None``
    on failure) and its return value is attached as ``data`` on the
    ``ComponentHealth`` (#6914).
    """

    async def _probe(request: Request | None = None) -> ComponentHealth:
        if request is None or not hasattr(request.app.state, attr):
            return ComponentHealth(
                name=probe_name,
                status="degraded",
                detail=f"app.state.{attr} not initialized",
                data=data_callback(None) if data_callback else None,
            )
        try:
            value = getattr(request.app.state, attr)
            if value is None:
                return ComponentHealth(
                    name=probe_name,
                    status="down",
                    detail=f"app.state.{attr} is None",
                    data=data_callback(None) if data_callback else None,
                )
            return ComponentHealth(
                name=probe_name,
                status="ok",
                data=data_callback(value) if data_callback else None,
            )
        except Exception as exc:
            return _error_health(probe_name, exc, data_callback)

    return _probe


def register_singleton_probe(
    name: str,
    peek: Callable,
    *,
    data_callback: Callable[[Any], dict] | None = None,
) -> None:
    """One-line wrapper: build + register a singleton-state probe (``peek`` only, #23426)."""
    register_health_probe(name)(probe_singleton(name, peek, data_callback=data_callback))


def register_redis_probe(
    name: str,
    *,
    database: str = "main",
    data_callback: Callable[[bool], dict] | None = None,
) -> None:
    """One-line wrapper: build + register a Redis-ping probe."""
    register_health_probe(name)(probe_redis_db(name, database=database, data_callback=data_callback))


def register_app_state_probe(
    name: str,
    attr: str,
    *,
    data_callback: Callable[[Any], dict] | None = None,
) -> None:
    """One-line wrapper: build + register an app.state.<attr> probe."""
    register_health_probe(name)(probe_app_state(name, attr, data_callback=data_callback))
