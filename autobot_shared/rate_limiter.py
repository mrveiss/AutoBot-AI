# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared Rate Limiter (Issue #4460)

Shared sliding-window rate limiter. The integrations, user-middleware, LLM
optimisation, gateway and conversation limiters use it. Not every limiter does:
``llm_shared/cross_worker_rate_limiter.py`` is separate and its docstring says why.

Algorithm: dual sliding window (per-minute + per-hour) backed by Redis for
distributed correctness. A Redis outage allows the request (fail-open) by
default. Single-window callers (``acquire_window``) can instead choose ``LOCAL``
or ``FAIL_CLOSED`` through ``window_failure_policy``; both can deny.

Tiered limits
-------------
Three named tiers map to default limits read from ``ssot_config``:

- ``anonymous``: unauthenticated callers (most restrictive)
- ``authenticated``: logged-in users
- ``privileged``: service accounts / admin users (least restrictive)

Scope key scheme
----------------
Keys follow the pattern ``autobot:rl:<prefix>:<identifier>`` so all rate
limit state lives under one predictable namespace prefix:

    user:{uuid}          → prefix "user"
    integration:{name}   → prefix "integration"
    llm:{provider}       → prefix "llm"
    conversation:{id}    → prefix "conversation"
    gateway:{platform}   → prefix "gateway"

Retry-After helper
------------------
``get_retry_after_seconds(key)`` returns the integer number of seconds the
caller should wait before the next request will be allowed.  Pass this value
directly in an HTTP ``Retry-After`` response header.

Custom single-window mode (Issue #12646)
-----------------------------------------
``acquire_window`` / ``get_remaining_in_window`` generalize the fixed
minute/hour windows above to an arbitrary caller-supplied ``window_seconds``
with an optional blocking ``wait=True`` mode (retry until a slot frees up
instead of rejecting). Folded in from ``agents/web_researcher.py``,
``security/threat_intelligence.py`` and ``api/secrets.py``, which each used
one configurable window rather than the dual minute/hour scheme.

Token-bucket mode (Issue #12646)
---------------------------------
``acquire_token`` is a distinct, in-process (not Redis-backed) continuous
-refill token-bucket algorithm with burst support, suited to smooth outbound
pacing against a fixed external rate (e.g. per-platform gateway limits:
Slack 1/sec, Discord 10/sec). Folded in from
``services/gateway/message_queue.py``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

from autobot_shared.env_utils import env_float
from autobot_shared.rate_limiter_window import LocalWindowCounter, WindowFailurePolicy
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.ssot_constants import TTL_2_HOURS

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Default tiered limits
# These are read at class-instantiation time from ssot_config when present,
# falling back to the constants below when the config key is absent.
# ---------------------------------------------------------------------------

# (requests_per_minute, requests_per_hour)
_TIER_DEFAULTS: dict[str, tuple[int, int]] = {
    "anonymous": (20, 500),
    "authenticated": (60, 2000),
    "privileged": (300, 10000),
}

# Namespace prefix for all rate-limit keys in Redis
_KEY_PREFIX = "autobot:rl"

# At most one fail-open warning per limiter instance per this many seconds, so a
# Redis outage cannot flood the log (#18617).
FAIL_OPEN_WARN_INTERVAL_SECONDS: float = env_float("AUTOBOT_RATE_LIMITER_FAIL_OPEN_WARN_INTERVAL", 60.0)


def _get_tier_defaults() -> dict[str, tuple[int, int]]:
    """Return tier limit defaults, preferring ssot_config when available."""
    try:
        from autobot_shared.ssot_config import config  # noqa: PLC0415

        return {
            "anonymous": (
                getattr(config, "rate_limit_anon_rpm", _TIER_DEFAULTS["anonymous"][0]),
                getattr(config, "rate_limit_anon_rph", _TIER_DEFAULTS["anonymous"][1]),
            ),
            "authenticated": (
                getattr(config, "rate_limit_auth_rpm", _TIER_DEFAULTS["authenticated"][0]),
                getattr(config, "rate_limit_auth_rph", _TIER_DEFAULTS["authenticated"][1]),
            ),
            "privileged": (
                getattr(config, "rate_limit_priv_rpm", _TIER_DEFAULTS["privileged"][0]),
                getattr(config, "rate_limit_priv_rph", _TIER_DEFAULTS["privileged"][1]),
            ),
        }
    except Exception:
        return dict(_TIER_DEFAULTS)


class RateLimiter:
    """Shared sliding-window rate limiter backed by Redis.

    Instantiate once per area with the appropriate scope prefix and default
    tier, then call ``is_allowed`` / ``record`` / ``get_retry_after_seconds``
    from async request handlers.

    Parameters
    ----------
    scope_prefix:
        Short label that distinguishes this rate-limiter instance, e.g.
        ``"user"``, ``"integration"``, ``"llm"``, ``"conversation"``,
        ``"gateway"``.  Combined with the caller-supplied *key* to form the
        Redis key ``autobot:rl:{scope_prefix}:{key}``.
    default_tier:
        One of ``"anonymous"``, ``"authenticated"``, ``"privileged"``.
        Determines the default (rpm, rph) limits when callers do not pass
        explicit limits.
    requests_per_minute:
        Override the per-minute window limit.  When *None*, the tier default
        is used.
    requests_per_hour:
        Override the per-hour window limit.  When *None*, the tier default is
        used.
    redis_database:
        Redis logical database name (default ``"main"``).
    log_label:
        When set, ``acquire_window`` logs a warning (label, limit, window --
        never the key) on each rejection; the default keeps it silent.
    window_failure_policy:
        What ``acquire_window`` does when Redis cannot answer: ``FAIL_OPEN`` (default,
        allow), ``LOCAL`` (enforce per process) or ``FAIL_CLOSED`` (deny) (#18087).
    """

    def __init__(
        self,
        scope_prefix: str,
        default_tier: str = "authenticated",
        requests_per_minute: int | None = None,
        requests_per_hour: int | None = None,
        redis_database: str = "main",
        log_label: str | None = None,
        window_failure_policy: WindowFailurePolicy = WindowFailurePolicy.FAIL_OPEN,
    ) -> None:
        self._prefix = scope_prefix
        self._window_policy = window_failure_policy
        self._local_windows = LocalWindowCounter()
        self._log_label = log_label
        # Logs name the limiter only (prefix + optional label), never a key (#18087).
        self._log_scope = f"{scope_prefix}/{log_label}" if log_label else scope_prefix
        self._db = redis_database
        tier_defaults = _get_tier_defaults()
        if default_tier not in tier_defaults:
            raise ValueError(f"Unknown tier '{default_tier}'. " f"Valid tiers: {list(tier_defaults)}")
        tier_rpm, tier_rph = tier_defaults[default_tier]
        self._rpm = requests_per_minute if requests_per_minute is not None else tier_rpm
        self._rph = requests_per_hour if requests_per_hour is not None else tier_rph
        # In-process token-bucket state (Issue #12646 fold-in) — keyed per
        # caller-supplied key, independent of the Redis-backed windows above.
        self._token_buckets: dict[str, dict[str, float]] = {}
        self._token_locks: dict[str, asyncio.Lock] = {}
        self._last_fail_open_warn: float | None = None
        #: Requests this limiter allowed because Redis was unavailable or errored.
        #: Unlike the throttled warning, every occurrence is counted, so a caller that
        #: must react to fail-open (a login path) can compare before/after (#20600).
        self.fail_open_count: int = 0

    def _warn_fail_open(self, reason: str) -> None:
        """Throttled warning (scope only, never a key) that Redis was down and a request was allowed (#18617)."""
        self.fail_open_count += 1
        if self._warn_due():
            logger.warning("rate_limiter: %s for limiter '%s'; allowing request (fail-open)", reason, self._log_scope)

    def _warn_due(self) -> bool:
        """True at most once per ``FAIL_OPEN_WARN_INTERVAL_SECONDS`` per instance (outage warnings)."""
        mono, last = time.monotonic(), self._last_fail_open_warn
        due = last is None or mono - last >= FAIL_OPEN_WARN_INTERVAL_SECONDS
        if due:
            self._last_fail_open_warn = mono
        return due

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def _redis_key(self, key: str, window: str) -> str:
        """Return the Redis key for the given scope key and window name."""
        return f"{_KEY_PREFIX}:{self._prefix}:{key}:{window}"

    async def is_allowed(
        self,
        key: str,
        requests_per_minute: int | None = None,
        requests_per_hour: int | None = None,
    ) -> bool:
        """Return True when the request may proceed without exceeding limits.

        Does **not** record the request; call ``record`` after the request
        completes (or call ``acquire`` which combines both).

        Parameters
        ----------
        key:
            Scope identifier, e.g. ``"user:abc123"`` or ``"github"``.
        requests_per_minute:
            Per-call override for the minute-window limit.
        requests_per_hour:
            Per-call override for the hour-window limit.
        """
        rpm = requests_per_minute if requests_per_minute is not None else self._rpm
        rph = requests_per_hour if requests_per_hour is not None else self._rph
        now = time.time()

        try:
            redis = await get_async_redis_client(database=self._db)
            if redis is None:
                self._warn_fail_open("Redis unavailable")
                return True

            minute_count = await self._window_count(redis, key, "minute", now, 60)
            if minute_count >= rpm:
                logger.debug(
                    "rate_limiter: minute limit hit for %s (%d/%d)",
                    self._log_scope,
                    minute_count,
                    rpm,
                )
                return False

            hour_count = await self._window_count(redis, key, "hour", now, 3600)
            if hour_count >= rph:
                logger.debug(
                    "rate_limiter: hour limit hit for %s (%d/%d)",
                    self._log_scope,
                    hour_count,
                    rph,
                )
                return False

            return True
        except Exception as exc:
            self._warn_fail_open(f"Redis error ({type(exc).__name__})")
            return True

    async def record(self, key: str) -> None:
        """Record that a request for *key* was dispatched.

        Uses a Redis sorted set where the score is the current epoch time.
        Old entries are pruned on each write to keep memory bounded.
        """
        now = time.time()
        try:
            redis = await get_async_redis_client(database=self._db)
            if redis is None:
                return

            hour_key = self._redis_key(key, "hour")
            pipe = redis.pipeline()
            # Add current timestamp as both score and member (unique via timestamp)
            pipe.zadd(hour_key, {f"{now}:{uuid.uuid4().hex}": now})
            # Remove entries older than one hour
            pipe.zremrangebyscore(hour_key, "-inf", now - 3600)
            # Expire the whole key after 2 hours so stale keys auto-clean
            pipe.expire(hour_key, TTL_2_HOURS)
            await pipe.execute()
        except Exception as exc:
            # An unrecorded request is effectively fail-open; class name only (#18617).
            self._warn_fail_open(f"record error ({type(exc).__name__})")

    async def acquire(
        self,
        key: str,
        requests_per_minute: int | None = None,
        requests_per_hour: int | None = None,
    ) -> bool:
        """Check and record atomically using Redis Lua script.

        Returns True when the request is allowed. Uses a Lua script to ensure
        atomicity and prevent race conditions where concurrent requests could
        bypass rate limits (Issue #9610 review fix).
        """
        rpm = requests_per_minute if requests_per_minute is not None else self._rpm
        rph = requests_per_hour if requests_per_hour is not None else self._rph
        now = time.time()

        try:
            redis = await get_async_redis_client(database=self._db)
            if redis is None:
                self._warn_fail_open("Redis unavailable")
                return True

            # Lua script for atomic check+record
            # Returns 1 if allowed, 0 if rate limited
            lua_script = f"""
            local hour_key = KEYS[1]
            local seq_key = KEYS[2]
            local now = tonumber(ARGV[1])
            local rpm = tonumber(ARGV[2])
            local rph = tonumber(ARGV[3])

            -- Count requests in minute and hour windows
            local minute_cutoff = now - 60
            local hour_cutoff = now - 3600
            local minute_count = redis.call('ZCOUNT', hour_key, minute_cutoff, '+inf')
            local hour_count = redis.call('ZCOUNT', hour_key, hour_cutoff, '+inf')

            -- Check limits
            if minute_count >= rpm or hour_count >= rph then
                return 0  -- Rate limited
            end

            -- Record request atomically
            -- Member unique per request: same-tick requests must not collapse (#18617)
            local seq = redis.call('INCR', seq_key)
            redis.call('EXPIRE', seq_key, {TTL_2_HOURS})
            redis.call('ZADD', hour_key, now, tostring(now) .. ':' .. seq)
            redis.call('ZREMRANGEBYSCORE', hour_key, '-inf', now - 3600)
            redis.call('EXPIRE', hour_key, {TTL_2_HOURS})

            return 1  -- Allowed
            """

            hour_key = self._redis_key(key, "hour")
            result = await redis.eval(lua_script, 2, hour_key, hour_key + ":seq", now, rpm, rph)
            allowed = bool(result)

            if not allowed:
                logger.debug(
                    "rate_limiter: limit hit for %s (rpm=%d, rph=%d)",
                    self._log_scope,
                    rpm,
                    rph,
                )

            return allowed

        except Exception as exc:
            self._warn_fail_open(f"Redis error ({type(exc).__name__})")
            return True

    async def get_retry_after_seconds(self, key: str) -> int:
        """Return integer seconds until the next request for *key* will be allowed.

        Inspects the oldest entry in the sliding window to compute the wait.
        Returns 0 when no limit is currently active.

        Suitable for use directly as the value of an HTTP ``Retry-After`` header.
        """
        now = time.time()
        try:
            redis = await get_async_redis_client(database=self._db)
            if redis is None:
                return 0

            hour_key = self._redis_key(key, "hour")
            minute_cutoff = now - 60
            hour_cutoff = now - 3600

            # Count entries in each window
            minute_count = await redis.zcount(hour_key, minute_cutoff, "+inf")
            hour_count = await redis.zcount(hour_key, hour_cutoff, "+inf")

            wait = 0.0

            if minute_count >= self._rpm:
                # Find the oldest entry in the minute window
                oldest_in_minute = await redis.zrangebyscore(
                    hour_key, minute_cutoff, "+inf", start=0, num=1, withscores=True
                )
                if oldest_in_minute:
                    # withscores yields the score as a float at runtime; redis-py
                    # types the member/score pair loosely, so coerce (#15134).
                    oldest_ts = float(oldest_in_minute[0][1])
                    wait = max(wait, 60.0 - (now - oldest_ts))

            if hour_count >= self._rph:
                oldest_in_hour = await redis.zrangebyscore(
                    hour_key, hour_cutoff, "+inf", start=0, num=1, withscores=True
                )
                if oldest_in_hour:
                    oldest_ts = float(oldest_in_hour[0][1])
                    wait = max(wait, 3600.0 - (now - oldest_ts))

            return max(0, int(wait) + 1)  # +1 for safe rounding
        except Exception as exc:
            # Exception text can carry host:port or a key: log the class only (#18617).
            logger.warning("rate_limiter: get_retry_after failed for '%s' (%s)", self._log_scope, type(exc).__name__)
            return 0

    # ------------------------------------------------------------------
    # Custom single-window mode (Issue #12646 fold-in)
    # ------------------------------------------------------------------

    async def acquire_window(
        self,
        key: str,
        max_requests: int,
        window_seconds: int,
        wait: bool = False,
        log_label: str | None = None,
    ) -> bool:
        """Atomic check+record against a single, arbitrary-size window.

        Generalizes the fixed minute/hour windows above to a caller-chosen ``window_seconds``,
        folded in from ``agents/web_researcher.py``, ``security/threat_intelligence.py`` and
        ``api/secrets.py`` (Issue #12646), which each used one configurable window.

        When *wait* is True, blocks (async sleep) and retries until a slot frees up
        instead of returning False. A *max_requests* <= 0 with *wait* raises
        ``ValueError``: no slot would ever free, so it is a config error, not a wait (#22614).

        A rejection is logged (label, limit, window; never *key*) only when
        *log_label* or the constructor's ``log_label`` is set (#18087).
        """
        if wait and max_requests <= 0:
            raise ValueError(f"rate limit must be greater than 0 to wait for a slot, got {max_requests}")
        while True:
            allowed, retry_after = await self._try_acquire_window(key, max_requests, window_seconds)
            if allowed or not wait:
                label = log_label or self._log_label
                if label and not allowed:
                    logger.warning("Rate limit exceeded: %s over %s requests/%ss", label, max_requests, window_seconds)
                return allowed
            await asyncio.sleep(max(retry_after, 0.05))

    async def _try_acquire_window(self, key: str, max_requests: int, window_seconds: int) -> tuple[bool, float]:
        """Single atomic try against the custom window.

        Returns ``(allowed, retry_after_seconds)``. Fails open (allowed=True)
        when Redis is unavailable, matching the graceful-degradation policy
        used everywhere else in this class.
        """
        now = time.time()
        try:
            redis = await get_async_redis_client(database=self._db)
            if redis is None:
                return self._window_unavailable(key, max_requests, window_seconds, "Redis unavailable")

            lua_script = """
            local win_key = KEYS[1]
            local seq_key = KEYS[2]
            local now = tonumber(ARGV[1])
            local window = tonumber(ARGV[2])
            local max_requests = tonumber(ARGV[3])
            local cutoff = now - window

            redis.call('ZREMRANGEBYSCORE', win_key, '-inf', cutoff)
            local count = redis.call('ZCARD', win_key)
            if count >= max_requests then
                local oldest = redis.call('ZRANGE', win_key, 0, 0, 'WITHSCORES')
                local retry_after = window
                if oldest[2] ~= nil then
                    retry_after = window - (now - tonumber(oldest[2]))
                end
                return {0, tostring(retry_after)}
            end

            -- Member unique per request: same-tick requests must not collapse (#18617)
            local seq = redis.call('INCR', seq_key)
            redis.call('EXPIRE', seq_key, window * 2)
            redis.call('ZADD', win_key, now, tostring(now) .. ':' .. seq)
            redis.call('EXPIRE', win_key, window * 2)
            return {1, "0"}
            """
            win_key = self._redis_key(key, "window")
            result = await redis.eval(lua_script, 2, win_key, win_key + ":seq", now, window_seconds, max_requests)
            return bool(result[0]), max(0.0, float(result[1]))
        except Exception as exc:
            return self._window_unavailable(
                key, max_requests, window_seconds, f"window acquire error ({type(exc).__name__})"
            )

    def _window_unavailable(self, key: str, max_requests: int, window_seconds: int, reason: str) -> tuple[bool, float]:
        """Apply ``window_failure_policy`` when Redis could not answer (#18087)."""
        if self._window_policy is WindowFailurePolicy.FAIL_OPEN:
            self._warn_fail_open(reason)
            return True, 0.0
        if self._warn_due():
            logger.warning("rate_limiter: %s for '%s'; policy=%s", reason, self._log_scope, self._window_policy.value)
        if self._window_policy is WindowFailurePolicy.FAIL_CLOSED:
            return False, float(window_seconds)
        return self._local_windows.try_acquire(f"{self._prefix}:{key}", max_requests, window_seconds)

    async def get_window_usage(self, key: str, window_seconds: int) -> tuple[int, float]:
        """Return ``(hits_in_window, seconds_until_the_oldest_hit_expires)`` for status endpoints."""
        local = f"{self._prefix}:{key}"
        try:
            redis = await get_async_redis_client(database=self._db)
            if redis is None:
                return self._local_windows.usage(local, window_seconds)
            now = time.time()
            win_key = self._redis_key(key, "window")
            live = await redis.zrangebyscore(win_key, now - window_seconds, "+inf", start=0, num=1, withscores=True)
            count = int(await redis.zcount(win_key, now - window_seconds, "+inf"))
            return count, (max(0.0, window_seconds - (now - float(live[0][1]))) if live else 0.0)
        except Exception as exc:
            logger.warning("rate_limiter: window usage error (%s) for '%s'", type(exc).__name__, self._log_scope)
            return self._local_windows.usage(local, window_seconds)

    def reset_local_windows(self) -> None:
        """Drop the per-process ``LOCAL``-policy fallback state (tests)."""
        self._local_windows.reset()

    async def get_remaining_in_window(self, key: str, max_requests: int, window_seconds: int) -> int:
        """Return how many more requests are allowed in the custom window.

        Folded in from ``security/threat_intelligence.py`` and
        ``api/secrets.py`` ``get_remaining()`` (Issue #12646).
        """
        now = time.time()
        try:
            redis = await get_async_redis_client(database=self._db)
            if redis is None:
                return self._remaining_unavailable(key, max_requests, window_seconds, "Redis unavailable")

            win_key = self._redis_key(key, "window")
            count = await redis.zcount(win_key, now - window_seconds, "+inf")
            return max(0, max_requests - int(count))
        except Exception as exc:
            return self._remaining_unavailable(
                key, max_requests, window_seconds, f"get_remaining error ({type(exc).__name__})"
            )

    def _remaining_unavailable(self, key: str, max_requests: int, window_seconds: int, reason: str) -> int:
        """Remaining quota when Redis could not answer, per ``window_failure_policy``."""
        if self._window_policy is WindowFailurePolicy.FAIL_OPEN:
            self._warn_fail_open(reason)
            return max_requests
        if self._window_policy is WindowFailurePolicy.FAIL_CLOSED:
            return 0
        used, _ = self._local_windows.usage(f"{self._prefix}:{key}", window_seconds)
        return max(0, max_requests - used)

    # ------------------------------------------------------------------
    # Token-bucket mode (Issue #12646 fold-in)
    # ------------------------------------------------------------------

    async def acquire_token(self, key: str, requests_per_second: float, burst_size: float) -> None:
        """Continuous-refill token-bucket acquire; blocks until a token frees.

        Distinct algorithm from the sliding windows above — in-process
        (not Redis-backed) state, suited to smooth outbound pacing against a
        fixed external rate with a burst allowance (e.g. per-platform
        gateway limits: Slack 1/sec, Discord 10/sec). Folded in from
        ``services/gateway/message_queue.py`` (Issue #12646); state is
        per-process, matching the fork's original semantics exactly.
        """
        lock = self._token_locks.setdefault(key, asyncio.Lock())
        async with lock:
            bucket = self._token_buckets.setdefault(key, {"tokens": 0.0, "last_refill": time.time()})
            while True:
                now = time.time()
                elapsed = now - bucket["last_refill"]
                bucket["tokens"] = min(burst_size, bucket["tokens"] + elapsed * requests_per_second)
                bucket["last_refill"] = now
                if bucket["tokens"] >= 1.0:
                    bucket["tokens"] -= 1.0
                    return
                wait_time = (1.0 - bucket["tokens"]) / requests_per_second
                await asyncio.sleep(wait_time)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _window_count(
        self,
        redis,
        key: str,
        window: str,
        now: float,
        window_seconds: int,
    ) -> int:
        """Return the number of recorded requests in the last *window_seconds*."""
        hour_key = self._redis_key(key, "hour")
        cutoff = now - window_seconds
        count = await redis.zcount(hour_key, cutoff, "+inf")
        return int(count)


__all__ = ["RateLimiter"]
