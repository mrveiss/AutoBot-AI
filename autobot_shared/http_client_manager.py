# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared ``aiohttp`` session manager (#15641).

Split out of :mod:`autobot_shared.http_client`, which now holds only the
process-wide singleton that hands this class out. Everything about the
transport itself lives here: session creation, the adaptive connection-pool
sizing loop, request execution, and the in-flight request accounting that
deferred pool recreation depends on.

``autobot_shared.http_client`` re-binds ``HTTPClientManager`` by importing it,
so ``from autobot_shared.http_client import HTTPClientManager`` still resolves.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Callable, Dict, Iterator

import aiohttp
from aiohttp import ClientSession, ClientTimeout, TCPConnector
from multidict import CIMultiDict

from autobot_shared.http_egress_guard import (
    _EgressPolicy,
    apply_egress_guard,
    assert_switch_allows,
    external_apis_disabled,
)

# #12656: import from the canonical source directly. This previously went via
# `constants.threshold_constants`, an autobot-backend module that is itself a
# pure re-export of ssot_constants — so autobot_shared depended on the backend
# to reach its own constants, and could not be imported standalone.
from autobot_shared.security.failure_description import describe_failed_request, describe_failure, keep_failed_address
from autobot_shared.single_flight import SingleFlight
from autobot_shared.ssot_constants import TimingConstants
from autobot_shared.tracing import get_trace_context

logger = logging.getLogger(__name__)


_W3C_TRACE_HEADERS = frozenset({"traceparent", "tracestate"})


def _with_trace_headers(headers) -> CIMultiDict:
    """A copy of *headers* (repeated values kept) plus the active trace context the caller did not set.

    ``traceparent`` and ``tracestate`` travel as a unit: a caller-set ``traceparent`` keeps the caller's
    ``tracestate`` and the active span's is not mixed in (#21685).
    """
    merged = CIMultiDict(headers or ())
    present = {name.lower() for name in merged}
    if "traceparent" in present:
        present |= _W3C_TRACE_HEADERS
    for name, value in get_trace_context().items():
        if name.lower() not in present:
            merged[name] = value
    return merged


#: Asked right before a request that carries a body leaves; it raises to stop the send.
_SEND_CHECK: ContextVar[Callable[[], None] | None] = ContextVar("http_send_check", default=None)


@contextmanager
def checked_before_send(check: Callable[[], None]) -> Iterator[None]:
    """Within the block ``check()`` runs, off the event loop, just before each body is sent; no redirect is followed."""
    token = _SEND_CHECK.set(check)
    try:
        yield
    finally:
        _SEND_CHECK.reset(token)


async def _ask_send_check(kwargs: Dict[str, Any]) -> None:
    if (check := _SEND_CHECK.get()) is None:
        return
    kwargs["allow_redirects"] = False  # a followed 307 or 308 sends the body again, to a host nobody checked (#18233)
    if kwargs.get("data") is not None or kwargs.get("json") is not None:
        await asyncio.to_thread(check)


class HTTPClientManager:
    """
    Singleton aiohttp ClientSession manager for efficient HTTP requests.
    Prevents creating new ClientSession for each request which causes resource exhaustion.
    """

    _instance: "HTTPClientManager" | None = None
    _instance_lock = threading.Lock()
    _session: ClientSession | None = None
    _lock = asyncio.Lock()

    def __new__(cls):
        """Create or return singleton HTTPClientManager instance (double-checked, #11637)."""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super(HTTPClientManager, cls).__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        """Initialize the HTTP client manager."""
        if not hasattr(self, "_initialized"):
            self._initialized = True
            self._session = None
            self._connector: TCPConnector | None = None
            self._closed = False
            self._session_flight: SingleFlight[None, None] = SingleFlight()
            self._request_count = 0
            self._error_count = 0
            self._counter_lock = asyncio.Lock()  # Lock for thread-safe counter access

            # Dynamic pool sizing configuration
            self._pool_min = 20  # Minimum pool size
            self._pool_max = 200  # Maximum pool size
            self._current_pool_size = 100  # Start at default
            self._pool_adjustment_interval = TimingConstants.STANDARD_TIMEOUT  # Adjust every 60s
            self._last_adjustment_time: float = 0.0
            self._active_requests = 0  # Track concurrent requests
            self._pending_pool_recreation = False  # Issue #352: Track deferred recreation

    async def get_session(self) -> ClientSession:
        """The shared aiohttp session, opened on first use or after it was closed."""
        if self._closed:
            raise RuntimeError("HTTPClientManager has been closed")

        if self._session is None or self._session.closed:
            await self._session_flight.run(None, self._open_session)
        if self._closed or self._session is None:  # close() began or ran before this caller resumed
            raise RuntimeError("HTTPClientManager has been closed")
        return self._session

    async def _open_session(self) -> None:
        async with self._lock:  # close() and a pool recreation take it too
            if self._closed:  # close() ran while this call waited for the lock
                raise RuntimeError("HTTPClientManager has been closed")
            if self._session is None or self._session.closed:
                await self._create_session()

    async def _create_session(self) -> None:
        """Create a new aiohttp ClientSession with optimized settings."""
        # Close existing session if any
        if self._session and not self._session.closed:
            await self._session.close()

        # Create connector with dynamic connection pooling
        self._connector = TCPConnector(
            limit=self._current_pool_size,  # Dynamic pool size
            limit_per_host=min(30, self._current_pool_size // 3),  # 1/3 of total pool
            ttl_dns_cache=300,  # DNS cache timeout
            enable_cleanup_closed=True,
        )

        timeout = ClientTimeout(
            total=30,  # Total timeout
            connect=5,  # Connection timeout
            sock_read=10,  # Socket read timeout
        )

        tracing = aiohttp.TraceConfig()
        tracing.on_request_exception.append(keep_failed_address)
        self._session = ClientSession(
            connector=self._connector,
            timeout=timeout,
            headers={"User-Agent": "AutoBot/1.0"},
            trace_configs=[tracing],
        )

        logger.info(f"Created new aiohttp ClientSession with pool size: {self._current_pool_size}")

    def _calculate_new_pool_size(self, utilization: float, error_rate: float) -> tuple[int, bool]:
        """
        Calculate new pool size based on utilization and error metrics.

        Args:
            utilization: Current pool utilization ratio
            error_rate: Current error rate ratio

        Returns:
            Tuple of (new_pool_size, was_adjusted). Issue #620.
        """
        old_size = self._current_pool_size
        new_size = old_size
        adjusted = False

        # Increase pool if under pressure
        if (utilization > 0.7 or error_rate > 0.05) and old_size < self._pool_max:
            new_size = min(int(old_size * 1.25), self._pool_max)
            adjusted = True
            logger.info(
                f"Increased connection pool: {old_size} → {new_size} "
                f"(utilization: {utilization:.1%}, error_rate: {error_rate:.1%})"
            )

        # Decrease pool if over-provisioned
        elif utilization < 0.2 and error_rate < 0.01 and old_size > self._pool_min:
            new_size = max(int(old_size * 0.85), self._pool_min)
            adjusted = True
            logger.info(f"Decreased connection pool: {old_size} → {new_size} " f"(utilization: {utilization:.1%})")

        return new_size, adjusted

    async def _handle_pool_recreation(self) -> None:
        """
        Handle session recreation after pool size change.

        Issue #352: Fixed race condition - don't recreate while requests in flight.
        Issue #620.
        """
        if self._active_requests > 0:
            self._pending_pool_recreation = True
            logger.info(
                f"Pool size changed to {self._current_pool_size} but "
                f"deferring session recreation ({self._active_requests} active requests)"
            )
        else:
            self._pending_pool_recreation = False
            logger.info("Recreating session with new pool size")
            # #23031: same lock as get_session(), so a concurrent request waits for the replacement
            # instead of creating a second session that this one then overwrites. Lock order is
            # _counter_lock -> _lock; nothing takes them the other way round.
            async with self._lock:
                if self._closed:  # close() won the lock first: a new session would never be closed
                    return
                await self._create_session()

    async def _adjust_pool_size(self) -> None:
        """
        Dynamically adjust connection pool size based on usage patterns.

        Increases pool size if utilization > 70% or error rate > 5%.
        Decreases pool size if utilization < 20% and error rate < 1%.
        """
        current_time = time.time()

        # Only adjust at specified intervals
        if current_time - self._last_adjustment_time < self._pool_adjustment_interval:
            return
        # #23031: stamped before the work, so a persistent failure retries once per interval, not per request.
        self._last_adjustment_time = current_time

        async with self._counter_lock:
            # Calculate utilization metrics
            utilization = self._active_requests / self._current_pool_size if self._current_pool_size > 0 else 0
            error_rate = self._error_count / self._request_count if self._request_count > 0 else 0

            # Issue #620: Use helper for pool size calculation
            new_size, adjusted = self._calculate_new_pool_size(utilization, error_rate)
            self._current_pool_size = new_size

            # Issue #620: Use helper for session recreation
            if adjusted and self._session and not self._session.closed:
                await self._handle_pool_recreation()

    async def request(
        self,
        method: str,
        url: str,
        *,
        suppress_error_log: bool = False,
        guard_egress: bool | None | _EgressPolicy = None,
        **kwargs,
    ) -> aiohttp.ClientResponse:
        """
        Make an HTTP request using the shared session.

        Args:
            method: HTTP method (GET, POST, etc.)
            url: Target URL
            suppress_error_log: When True, log request failures at DEBUG instead
                of ERROR. Pass this only from call sites where failure is
                expected and noisy (e.g. health probes to optional services like
                Ollama / NPU worker). Default False so genuine outbound-call
                failures are still surfaced at ERROR everywhere else (#9767).
            guard_egress: Opt in to SSRF validation of *url* (#13625, Rule 8).
                ``None`` (default) means **no guarding**, which is the behaviour
                every existing caller has today. Pass ``False`` to permit only
                public addresses, or ``True`` to additionally permit RFC-1918/ULA
                when the deployment has enabled it — loopback, link-local
                (incl. cloud metadata), multicast, reserved and unspecified are
                refused in both cases.

                Deliberately opt-in rather than default-on: this client is shared
                by ~103 call sites, most of them internal service-to-service
                traffic (NPU workers, SLM nodes) that legitimately targets private
                addresses. Guarding everything here would either break that
                traffic or silently widen egress policy for all of it. Pass
                ``autobot_shared.http_egress_guard.EGRESS_POLICY`` (#17576) for the general rule: origins on the
                internal allowlist bypass, everything else must be public. Connectors
                and integrations pass this explicitly, so "this request is
                guarded" is visible at the call site.
            **kwargs: Additional arguments for aiohttp request

        Returns:
            ClientResponse: The response object. The active-request slot taken
                by this call is **caller-owned** on the success path — the
                caller MUST call ``decrement_active()`` once the response is
                fully consumed. Failures decrement here, before raising.

        Note: For streaming responses, caller should use increment_active()/decrement_active()
        to prevent pool recreation during streaming.

        Issue #12981: prefer ``tracked_request()`` (or the ``*_json()`` helpers
        built on it) unless you genuinely need to hold a raw response open
        beyond a single block — it balances the counter for you and therefore
        cannot be forgotten.
        """
        if guard_egress is not None:
            # A guard on the initial URL alone is worthless: aiohttp follows
            # redirects by default, so one 302 reaches anything the guard just
            # refused — including cloud metadata (#13625). Refuse redirects on
            # guarded requests instead of validating a URL we then abandon.
            if kwargs.get("allow_redirects"):
                raise ValueError(
                    "guard_egress cannot be combined with allow_redirects=True — a redirect escapes the check. "
                    "Use autobot_shared.security.ssrf_guard.pinned_request_with_redirects, which re-validates "
                    "and re-pins every hop."
                )
            kwargs["allow_redirects"] = False
            await apply_egress_guard(url, guard_egress)
        else:
            # #19822: the unguarded route still refuses a public destination while the privacy switch is on.
            await assert_switch_allows(url)
            if external_apis_disabled():
                # The check judged this URL only; a followed redirect would reach a destination it never saw.
                kwargs["allow_redirects"] = False

        # #23031: awaited inline. It used to be spawned per request with ``fire_and_forget``, and the
        # task only runs at the caller's next suspension: a request that returned without one left it
        # pending. The check is interval-gated (a clock read when nothing is due), so it costs nothing
        # on the hot path. An adjustment failure must never fail the request it rode on.
        try:
            await self._adjust_pool_size()
        except Exception as exc:
            logger.error("http-client pool adjustment failed: %s", describe_failure(exc))

        session = await self.get_session()

        # Track active requests for utilization calculation
        await self.increment_active()
        try:
            await _ask_send_check(kwargs)
        except BaseException:  # refused or cancelled: nothing was sent, so it is not a failed request
            self._release_active_slot()
            raise

        failed: Dict[str, Any] = {}
        # Issue #697: Inject W3C trace context into outgoing headers
        try:
            kwargs["headers"] = _with_trace_headers(kwargs.pop("headers", None))
            return await session.request(method, url, trace_request_ctx=failed, **kwargs)
        except Exception as e:
            # Also decrement active on error since we're not returning response
            self._error_count += 1
            self._release_active_slot()
            # A probe of an optional service opts out (#9767). Only the host: the error may quote a token (#23989).
            level = logging.DEBUG if suppress_error_log else logging.ERROR
            logger.log(level, "HTTP request failed: %s", describe_failed_request(method, failed.get("url", ""), e))
            raise
        except BaseException:
            # A cancellation (an ``asyncio.timeout`` deadline, a cancelled task) is not an ``Exception``: without
            # this the slot taken by ``increment_active`` above would never be released (#23307).
            self._release_active_slot()
            raise

    def _release_active_slot(self) -> None:
        """Give back the slot ``increment_active`` took, clamped at 0, without awaiting anything (#23307).

        It runs on failure and cancellation paths, where awaiting ``_counter_lock`` could itself be cancelled and skip
        the release. A plain read-modify-write with no ``await`` in it cannot interleave with the other writers: each
        locked modification of ``_active_requests`` (``increment_active``, ``decrement_active``) is also a single
        statement with no ``await`` between the read and the write.
        """
        self._active_requests = max(0, self._active_requests - 1)

    async def increment_active(self) -> None:
        """
        Increment the active-request counter (thread-safe).

        Issue #11656: extracted from ``request()`` so both ``request()`` and
        ``tracked_session()`` share the SAME counter-increment mechanism
        instead of duplicating the lock/increment logic.
        """
        async with self._counter_lock:
            self._request_count += 1
            self._active_requests += 1

    @asynccontextmanager
    async def tracked_session(self) -> AsyncIterator[ClientSession]:
        """
        Async context manager for raw-session access that participates in
        active-request tracking.

        Issue #11656: callers using the raw ``get_session()`` (e.g. the Jina
        fetch in ``media/link/pipeline.py``) were invisible to the
        pool-recreation guard in ``_handle_pool_recreation()`` — a resize
        driven by concurrent ``request()`` traffic could close the shared
        session mid-flight. This helper increments/decrements the SAME
        ``_active_requests`` counter that ``request()`` uses (via
        ``increment_active()``/``decrement_active()``), so deferred pool
        recreation now also accounts for in-flight raw-session users.

        Usage:
            async with http_client.tracked_session() as session:
                async with session.get(url) as response:
                    ...

        Exception-safe: the counter is always decremented, even if the
        caller raises.
        """
        await self.increment_active()
        try:
            session = await self.get_session()
            yield session
        finally:
            await self.decrement_active()

    async def decrement_active(self) -> None:
        """
        Decrement active request counter and potentially trigger deferred pool recreation.

        Issue #680: Call this when a streaming response is fully consumed, not when the
        initial request completes. This prevents pool recreation from closing streaming
        connections mid-stream.

        Usage:
            response = await http_client.post(url, ...)
            try:
                async with response:
                    # stream the response
            finally:
                await http_client.decrement_active()
        """
        should_recreate = False
        async with self._counter_lock:
            self._active_requests = max(0, self._active_requests - 1)
            # Issue #352: Check if we should apply deferred pool recreation
            if (
                self._active_requests == 0
                and self._pending_pool_recreation
                and self._session
                and not self._session.closed
            ):
                self._pending_pool_recreation = False
                should_recreate = True

        # Issue #352: Apply deferred recreation outside of lock to avoid deadlock
        if should_recreate:
            logger.info("Applying deferred session recreation " f"(new pool size: {self._current_pool_size})")
            # #23031: _counter_lock is released above, so taking _lock here keeps the order
            # _counter_lock -> _lock and stops a concurrent get_session() creating a second session.
            async with self._lock:
                if self._closed:  # close() won the lock first: a new session would never be closed
                    return
                await self._create_session()

    @asynccontextmanager
    async def tracked_request(self, method: str, url: str, **kwargs) -> AsyncIterator[aiohttp.ClientResponse]:
        """
        Issue a request and yield a response whose active-request slot is
        released automatically when the block exits.

        Issue #12981: ``request()`` increments ``_active_requests`` on every
        call but only decrements it on the failure path, delegating the
        success-path decrement to the caller. Repo-wide, essentially no caller
        honoured that contract, so the counter only ever grew — permanently
        skewing ``_adjust_pool_size()`` utilisation and making the
        ``_active_requests == 0`` gate in ``decrement_active()`` (deferred pool
        recreation) unreachable.

        This helper owns the FULL lifecycle — request, response body, and the
        counter — so the decrement cannot be forgotten. Use it for any request
        whose response is consumed within a single block; use ``request()``
        plus an explicit ``decrement_active()`` only when the response must
        outlive the block (streaming, #680).

        Usage:
            async with http_client.tracked_request("GET", url) as response:
                response.raise_for_status()
                data = await response.json()

        Exception-safe: the counter is always decremented, even if the caller
        raises. A failure inside ``request()`` itself decrements there, so the
        slot is never released twice.
        """
        # ``guard_egress`` (#13625) passes straight through to ``request``.
        response = await self.request(method, url, **kwargs)
        try:
            async with response:
                yield response
        finally:
            await self.decrement_active()

    async def get(self, url: str, **kwargs) -> aiohttp.ClientResponse:
        """
        Convenience method for GET requests.

        Returns a raw caller-owned response: call ``decrement_active()`` when
        it is fully consumed, or prefer ``tracked_request("GET", ...)`` which
        balances the counter for you (#12981).
        """
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs) -> aiohttp.ClientResponse:
        """
        Convenience method for POST requests.

        Returns a raw caller-owned response: call ``decrement_active()`` when
        it is fully consumed, or prefer ``tracked_request("POST", ...)`` which
        balances the counter for you (#12981).
        """
        return await self.request("POST", url, **kwargs)

    async def get_json(self, url: str, **kwargs) -> Dict[str, Any]:
        """
        Make a GET request and return JSON response.

        Owns the full request lifecycle, so the active-request counter is
        balanced automatically (#12981).

        Args:
            url: Target URL
            **kwargs: Additional arguments for request

        Returns:
            Dict containing the JSON response
        """
        async with self.tracked_request("GET", url, **kwargs) as response:
            response.raise_for_status()
            return await response.json()

    async def post_json(self, url: str, json_data: Dict[str, Any], **kwargs) -> Dict[str, Any]:
        """
        Make a POST request with JSON data and return JSON response.

        Owns the full request lifecycle, so the active-request counter is
        balanced automatically (#12981).

        Args:
            url: Target URL
            json_data: Data to send as JSON
            **kwargs: Additional arguments for request

        Returns:
            Dict containing the JSON response
        """
        async with self.tracked_request("POST", url, json=json_data, **kwargs) as response:
            response.raise_for_status()
            return await response.json()

    async def close(self) -> None:
        """Close the HTTP client session and cleanup resources."""
        async with self._lock:
            self._closed = True  # before the first await: from here on no caller is handed the session
            if self._session and not self._session.closed:
                await self._session.close()
                logger.info(
                    f"Closed HTTP client session. "
                    f"Total requests: {self._request_count}, "
                    f"Errors: {self._error_count}"
                )

            self._session = None
            self._connector = None

    def get_stats(self) -> Dict[str, Any]:
        """Get client usage statistics."""
        utilization = self._active_requests / self._current_pool_size if self._current_pool_size > 0 else 0

        return {
            "total_requests": self._request_count,
            "total_errors": self._error_count,
            "active_requests": self._active_requests,
            "error_rate": (self._error_count / self._request_count if self._request_count > 0 else 0),
            "session_active": bool(self._session and not self._session.closed),
            "pool_size": {
                "current": self._current_pool_size,
                "min": self._pool_min,
                "max": self._pool_max,
                "utilization": utilization,
            },
        }

    async def __aenter__(self):
        """Async context manager entry."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Async context manager exit."""
        await self.close()
