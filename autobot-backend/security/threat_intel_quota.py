# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-day / per-month request quotas and slot acquisition for the threat-intel providers (#22614).

The per-minute window lives in ``autobot_shared.rate_limiter``. This module adds the
VirusTotal public-API daily and monthly quotas and the URLVoid (APIVoid) plan's monthly credits, so an
exhausted quota is a clear ``quota_exhausted`` result and never a blocked wait or an outbound call. It also resolves
provider keys on every read, so a key saved on ``/secrets`` applies without a restart.
"""

import time
from typing import Any, Dict

from autobot_shared.env_utils import env_int_clamped, env_raw, env_str
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.ssot_config import config as _ssot
from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key

logger = get_logger(__name__)

VIRUSTOTAL = "virustotal"
URLVOID = "urlvoid"
RATE_WINDOW_SECONDS = 60
_DAY_SECONDS = 86400
_MONTH_SECONDS = 31 * _DAY_SECONDS

#: VirusTotal public-API request quotas (env AUTOBOT_VIRUSTOTAL_DAILY_QUOTA / _MONTHLY_QUOTA).
VIRUSTOTAL_DAILY_QUOTA = env_int_clamped("AUTOBOT_VIRUSTOTAL_DAILY_QUOTA", 500, min_v=1)
VIRUSTOTAL_MONTHLY_QUOTA = env_int_clamped("AUTOBOT_VIRUSTOTAL_MONTHLY_QUOTA", 15500, min_v=1)

#: Monthly credits per URLVoid (APIVoid) plan, as published at https://www.apivoid.com/pricing/ (read 2026-12-11).
#: A domain-reputation call costs 1 credit per HTTP-200 response (https://docs.apivoid.com/domain-reputation-api/).
#: No plan publishes a daily cap and there is no free plan, only a trial of Basic (#22614, #23063).
URLVOID_PLAN_MONTHLY_CREDITS: Dict[str, int] = {
    "basic": 50_000,
    "startup": 250_000,
    "growth": 1_000_000,
    "business": 2_500_000,
}
URLVOID_DEFAULT_PLAN = "basic"


def _urlvoid_plan() -> str:
    """The configured plan (env AUTOBOT_URLVOID_PLAN); an unknown name falls back to the default, logged."""
    plan = env_str("AUTOBOT_URLVOID_PLAN", URLVOID_DEFAULT_PLAN).strip().lower()
    if plan in URLVOID_PLAN_MONTHLY_CREDITS:
        return plan
    logger.warning("threat-intel: unknown AUTOBOT_URLVOID_PLAN %r; using %s", plan, URLVOID_DEFAULT_PLAN)
    return URLVOID_DEFAULT_PLAN


def urlvoid_periods() -> Dict[str, int]:
    """URLVoid limits by period: the plan's month (or AUTOBOT_URLVOID_MONTHLY_QUOTA), a day only when set.

    An absent period is never counted or enforced: the provider publishes no daily cap (#22614).
    """
    month = env_int_clamped("AUTOBOT_URLVOID_MONTHLY_QUOTA", URLVOID_PLAN_MONTHLY_CREDITS[_urlvoid_plan()], min_v=1)
    if not env_raw("AUTOBOT_URLVOID_DAILY_QUOTA"):
        return {"month": month}
    return {"day": env_int_clamped("AUTOBOT_URLVOID_DAILY_QUOTA", month, min_v=1), "month": month}


#: Per-provider limits by period; a provider counts and enforces only the periods it lists.
_QUOTAS: Dict[str, Dict[str, int]] = {
    VIRUSTOTAL: {"day": VIRUSTOTAL_DAILY_QUOTA, "month": VIRUSTOTAL_MONTHLY_QUOTA},
    URLVOID: urlvoid_periods(),
}
_PERIOD_SECONDS = {"day": _DAY_SECONDS, "month": _MONTH_SECONDS}
_PERIOD_FORMAT = {"day": "%Y%m%d", "month": "%Y%m"}
_PERIOD_LABEL = {"day": "daily", "month": "monthly"}


class LazyProviderKey:
    """Descriptor: an explicit key if given, else the vault-first key resolved on every read."""

    def __init__(self, env_var: str, config_attr: str) -> None:
        self._env_var = env_var
        self._config_attr = config_attr

    def __get__(self, obj: Any, owner: Any = None) -> Any:
        if obj is None:
            return self
        if explicit := obj.__dict__.get("_explicit_key"):
            return explicit
        try:
            return resolve_provider_key(self._env_var, getattr(_ssot, self._config_attr))
        except VaultKeyUnavailableError as exc:  # #22614: an unreadable vault is "no key", not a 500
            logger.error("threat-intel: %s key unavailable from the vault (%s); provider disabled", self._env_var, exc)
            return ""

    def __set__(self, obj: Any, value: str | None) -> None:
        obj.__dict__["_explicit_key"] = value


def _counter_key(provider: str, period: str) -> str:
    return f"threat_intel:quota:{provider}:{period}:{time.strftime(_PERIOD_FORMAT[period], time.gmtime())}"


def _blocked(error: str, reason: str) -> Dict[str, Any]:
    return {"success": False, "error": error, "score": None, "limit_reason": reason}


async def _consume(
    redis: Any, provider: str, only: frozenset[str] | None = None, spent_keys: Dict[str, str] | None = None
) -> str | None:
    """Spend one request from every period (or just *only*); return the exhausted period (refunding) or None.

    ``spent_keys``, when given, receives the counter key actually incremented for each period.
    """
    spent = []
    for period, limit in _QUOTAS[provider].items():
        if only is not None and period not in only:
            continue
        key = _counter_key(provider, period)
        used = await redis.incr(key)
        await redis.expire(key, _PERIOD_SECONDS[period] * 2)
        spent.append(key)
        if spent_keys is not None:
            spent_keys[period] = key
        if used > limit:
            for refund in spent:
                await redis.decr(refund)
            return period
    return None


async def consume_quota(
    provider: str, only: frozenset[str] | None = None, spent_keys: Dict[str, str] | None = None
) -> str | None:
    """Spend one request from each period (or just *only*); return the exhausted period or None (fail-open)."""
    if provider not in _QUOTAS:
        return None
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            logger.warning("threat-intel quota: Redis unavailable, %s quota not enforced", provider)
            return None
        return await _consume(redis, provider, only, spent_keys)
    except Exception as exc:
        logger.warning("threat-intel quota: %s check failed (%s), not enforced", provider, type(exc).__name__)
        return None


async def _refund_reservation(spent: Dict[str, str]) -> None:
    """Give back the counter units a request reserved (best effort, like the quota itself: fail-open).

    Each unit leaves ``spent`` before it is decremented, so a later cleanup that refunds the same ledger again
    cannot return it twice, even when this one is cancelled mid-decrement.
    """
    try:
        redis = await get_async_redis_client(database="main")
        for period in list(spent) if redis else ():
            key = spent.pop(period)  # out of the ledger first: a cancel mid-decrement loses one decrement (fail-open)
            await redis.decr(key)  # and never returns the unit twice
    except Exception as exc:
        logger.warning("threat-intel quota: refund failed (%s)", type(exc).__name__)


def _exhausted(provider: str, period: str) -> Dict[str, Any]:
    logger.warning("threat-intel: %s %s quota exhausted; not calling out", provider, period)
    return _blocked(f"{provider} {_PERIOD_LABEL[period]} quota exhausted", "quota_exhausted")


def _period_stamp(provider: str) -> Dict[str, str]:
    """The counter key of each period now in force: a key changes when a UTC day or month rolls over."""
    return {period: _counter_key(provider, period) for period in _QUOTAS.get(provider, {})}


async def refund_unbilled(held: Dict[str, str]) -> None:
    """Return a granted request's units when the provider did not bill it: APIVoid charges only an HTTP 200 (#23063)."""
    if held:
        await _refund_reservation(held)


async def _reserve_rolled_over(provider: str, spent: Dict[str, str]) -> str | None:
    """The wait can cross UTC midnight: spend again in only the periods that rolled over; the exhausted period or None.

    On success the new keys replace the rolled-over ones in ``spent``; on exhaustion everything is returned.
    """
    now = _period_stamp(provider)
    changed = frozenset(period for period, key in spent.items() if now.get(period) != key)
    if not changed:
        return None
    fresh: Dict[str, str] = {}
    try:
        period = await consume_quota(provider, changed, spent_keys=fresh)
    except BaseException:  # cancelled mid-way: the units already incremented are in no ledger the caller can see
        await _refund_reservation(fresh)
        raise
    if period:
        await _refund_reservation(spent)  # nothing is sent, so the first reservation is returned too
        return period
    spent.update(fresh)
    return None


async def acquire_provider_slot(
    limiter: Any, rl_key: str, provider: str, per_minute: int, held: Dict[str, str] | None = None
) -> Dict[str, Any] | None:
    """Spend a quota unit, then take a per-minute slot; None when granted, else the error result to return.

    A non-positive minute limit is refused before any quota is spent, so refusals never drain it. The quota is
    checked before the wait, so an exhausted quota never burns a per-minute slot (#22614). ``held`` (the caller's
    reservation ledger, #23063) receives the counter keys really incremented: empty when Redis is down (fail-open
    spends nothing) or when this returns an error. A wait that fails or is cancelled returns the unit before
    propagating, so repeated cancelled lookups cannot drain the quota.
    """
    if per_minute < 1:
        logger.error("threat-intel: %s rate limit %s is not positive; refusing to call out", provider, per_minute)
        return _blocked(f"{provider} rate limit is misconfigured (must be greater than 0)", "rate_limit_misconfigured")
    spent: Dict[str, str] = held if held is not None else {}
    if period := await consume_quota(provider, spent_keys=spent):
        spent.clear()  # the exhausted request spent nothing: its units were already returned
        return _exhausted(provider, period)
    try:
        await limiter.acquire_window(rl_key, max_requests=per_minute, window_seconds=RATE_WINDOW_SECONDS, wait=True)
        if period := await _reserve_rolled_over(provider, spent):
            return _exhausted(provider, period)
    except BaseException:
        await _refund_reservation(spent)
        raise
    return None


async def _read_used(provider: str, period: str) -> int | None:
    """Requests spent in the current *period*; None when the counter cannot be read (never a silent 0)."""
    try:
        redis = await get_async_redis_client(database="main")
        return int(await redis.get(_counter_key(provider, period)) or 0) if redis else None
    except Exception as exc:
        logger.warning("threat-intel quota: status read failed (%s)", type(exc).__name__)
        return None


async def quota_status(provider: str) -> Dict[str, Any] | None:
    """Used / limit / exhausted per period for the status endpoint (None when the provider has no quota)."""
    if provider not in _QUOTAS:
        return None
    out: Dict[str, Any] = {}
    for period, limit in _QUOTAS[provider].items():
        used = await _read_used(provider, period)
        out[period] = {"limit": limit, "used": used, "exhausted": used is not None and used >= limit}
    out["exhausted"] = any(p["exhausted"] for p in out.values())
    return out
