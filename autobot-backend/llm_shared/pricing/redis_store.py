# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Redis-backed pricing cache and override store (GH#6480).

Key format:
  model_pricing:{provider}:{model_id}  →  JSON ModelPricing dict
  model_pricing:by_model:{model_id}     →  JSON ModelPricing dict, bare model names only (#16229)
  model_pricing:override:{model_id}     →  JSON ModelPricing dict, an operator's override: no TTL,
                                           never written by a refresh (#16229)
  model_pricing:refresh_status          →  JSON {source: {last_refresh_at, last_attempt_at, success, model_count}}
  model_pricing:crosscheck              →  JSON CrossCheckReport of the last refresh (#16229)

``last_refresh_at`` is the last SUCCESSFUL refresh. A failed attempt keeps it, so a failing
source ages into "stale" instead of being re-stamped fresh (#16229).
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from llm_shared.pricing.sources import ModelPricing

logger = get_logger(__name__)

_KEY_PREFIX = "model_pricing"
_STATUS_KEY = f"{_KEY_PREFIX}:refresh_status"

# Hours between automatic refreshes (#16231): the beat cadence celery_app.py
# schedules pricing.refresh_daily at, imported from here rather than the other
# way round because llm_shared must not import services (celery_app.py lives
# there). One value, read by both.
REFRESH_INTERVAL_HOURS: int = env_int("AUTOBOT_PRICING_REFRESH_INTERVAL_HOURS", 24)

# The TTL is the cadence plus one hour, so it can never be shorter than the
# interval it is meant to outlast — a longer cadence keeps stored prices
# around for exactly one more refresh's grace period, never less (#16231).
_TTL_SECONDS = (REFRESH_INTERVAL_HOURS + 1) * 60 * 60
_BY_MODEL_PREFIX = f"{_KEY_PREFIX}:by_model"
_CROSSCHECK_KEY = f"{_KEY_PREFIX}:crosscheck"
_OVERRIDE_PREFIX = f"{_KEY_PREFIX}:override"


def _model_key(provider: str, model_id: str) -> str:
    return f"{_KEY_PREFIX}:{provider}:{model_id}"


def _by_model_key(model_id: str) -> str:
    return f"{_BY_MODEL_PREFIX}:{model_id.lower()}"


def _is_renewable_price_key(key: str) -> bool:
    """Whether *key* holds a price whose TTL may be re-armed through an outage.

    Excludes two things that live under the same prefix and must not be renewed:
    an operator override, which carries no TTL by design (#16229) and would be
    given a deadline it was never meant to have; and the refresh-status and
    cross-check records, which describe *when a refresh last succeeded* -- and a
    failed refresh whose status key had been renewed would report itself as
    recent, which is the manufactured freshness this whole area is about.
    """
    return not key.startswith(_OVERRIDE_PREFIX) and key not in (_STATUS_KEY, _CROSSCHECK_KEY)


def _override_key(model_id: str) -> str:
    return f"{_OVERRIDE_PREFIX}:{model_id.lower()}"


_OPTIONAL_RATES = (
    "cache_read_per_1m",
    "cache_write_per_1m",
    "audio_input_per_1m",
    "audio_output_per_1m",
    "audio_cache_read_per_1m",
)


def _with_listed_rates(override: ModelPricing, listed: ModelPricing | None) -> ModelPricing:
    """An override with each optional rate it does not state taken from the refreshed price (#16326)."""
    if listed is None:
        return override
    unstated = {name: getattr(listed, name) for name in _OPTIONAL_RATES if getattr(override, name) is None}
    return replace(override, **unstated)


def _previous_success(previous: object) -> str | None:
    """The last successful refresh time in a stored status record, if any."""
    if not isinstance(previous, dict):
        return None
    if "last_attempt_at" in previous:  # already in the #16229 shape
        return previous.get("last_refresh_at")
    # Pre-#16229 records stamped every attempt; only a successful one carried a real time.
    return previous.get("last_refresh_at") if previous.get("success") else None


class PricingRedisStore:
    """Async thin wrapper around Redis for pricing data."""

    def __init__(self, database: str = "analytics") -> None:
        self._database = database

    async def _redis(self):
        return await get_async_redis_client(database=self._database)

    async def _read(self, key: str) -> ModelPricing | None:
        """The ModelPricing stored at *key*; None on a miss or an unreachable store."""
        try:
            redis = await self._redis()
            if redis is None:
                return None
            raw = await redis.get(key)
            return ModelPricing.from_dict(json.loads(raw)) if raw else None
        except Exception as exc:
            logger.warning("PricingRedisStore read of %s failed: %s", key, exc)
            return None

    async def get(self, provider: str, model_id: str) -> ModelPricing | None:
        return await self._read(_model_key(provider, model_id))

    async def get_all_by_model(self) -> dict[str, ModelPricing]:
        """Every bare-model-name entry, for `llm_shared.pricing.sync_cache`'s mirror (#16230).

        Deliberately does NOT swallow a Redis-unreachable failure into `{}`
        the way `get_all_for_provider` does -- that caller reads a provider's
        prices as one of several signals, tolerating a soft miss. This one
        feeds a snapshot that must distinguish "reached Redis, genuinely
        empty" from "could not reach Redis" (#16316's cold-cache rule): the
        first is a real `{}`, the second must not silently look like one, or
        a Redis hiccup would empty a process's cache of every real price.
        Raises so the caller's own tick handler decides what "failed" means.
        """
        redis = await self._redis()
        if redis is None:
            raise ConnectionError("PricingRedisStore: no Redis client available")
        result = await self._read_pattern(redis, f"{_BY_MODEL_PREFIX}:*")
        # Operator overrides last, so they win (#16230 review). An override is
        # the emergency lever -- `set_override` is what every cold-cache warning
        # in this codebase tells an operator to reach for -- and it wrote to a
        # prefix this read did not scan, so the synchronous budget and cost
        # paths went on using the catalogue price and the lever did nothing.
        overrides = await self._read_pattern(redis, f"{_OVERRIDE_PREFIX}:*")
        result.update({name: _with_listed_rates(price, result.get(name)) for name, price in overrides.items()})
        return result

    async def _read_pattern(self, redis, pattern: str) -> dict[str, ModelPricing]:
        """Every parseable entry under *pattern*, keyed by lower-case model id.

        A record that will not parse raises rather than being dropped. Dropping
        it produced the failure this store exists to prevent: `refresh_snapshot`
        installs whatever comes back with a fresh `fetched_at`, so a catalogue
        missing one paid model looks exactly as healthy as a complete one, and
        that model silently becomes unpriced. Raising instead leaves the
        previous snapshot in place -- stale but whole -- which is the behaviour
        `PricingCacheScheduler._tick` is already written for (#16316).
        """
        keys = [k async for k in redis.scan_iter(pattern)]
        if not keys:
            return {}
        values = await redis.mget(*keys)
        result: dict[str, ModelPricing] = {}
        for key, raw in zip(keys, values):
            if raw is None:
                continue
            try:
                pricing = ModelPricing.from_dict(json.loads(raw))
            except Exception as exc:
                raise ValueError(f"PricingRedisStore: unparseable pricing record at {key!r}") from exc
            result[pricing.model_id.lower()] = pricing
        return result

    async def get_all_for_provider(self, provider: str) -> dict[str, ModelPricing]:
        try:
            redis = await self._redis()
            if redis is None:
                return {}
            pattern = f"{_KEY_PREFIX}:{provider}:*"
            keys = [k async for k in redis.scan_iter(pattern)]
            if not keys:
                return {}
            values = await redis.mget(*keys)
            result: dict[str, ModelPricing] = {}
            for key, raw in zip(keys, values):
                if raw is None:
                    continue
                try:
                    pricing = ModelPricing.from_dict(json.loads(raw))
                    result[pricing.model_id] = pricing
                except Exception:
                    pass
            return result
        except Exception as exc:
            logger.warning("PricingRedisStore.get_all_for_provider failed for %s: %s", provider, exc)
            return {}

    async def set_override(self, pricing: ModelPricing) -> bool:
        """Store an operator's emergency price for a model (admin_pricing, GH#6480).

        It lives apart from the refreshed prices and carries no TTL, so no refresh can
        overwrite or expire it: it stands until an operator removes it (#16229).
        """
        try:
            redis = await self._redis()
            if redis is None:
                return False
            await redis.set(_override_key(pricing.model_id), json.dumps(pricing.to_dict()))
            return True
        except Exception as exc:
            logger.warning("PricingRedisStore.set_override failed for %s: %s", pricing.model_id, exc)
            return False

    async def get_override(self, model_id: str) -> ModelPricing | None:
        return await self._read(_override_key(model_id))

    async def get_by_model(self, model_id: str) -> ModelPricing | None:
        """A refreshed price by bare model name, whichever catalogue it came from (#16229)."""
        return await self._read(_by_model_key(model_id))

    async def resolve(self, model_id: str) -> ModelPricing | None:
        """The price to charge for a model: an operator's override, else the refreshed price."""
        override = await self.get_override(model_id)
        listed = await self.get_by_model(model_id)
        return listed if override is None else _with_listed_rates(override, listed)

    async def set_many(self, pricings: dict[str, ModelPricing]) -> int:
        """Write multiple ModelPricing entries; return count of successful writes."""
        return await self._setex_many([(_model_key(p.provider, p.model_id), p.to_dict()) for p in pricings.values()])

    async def set_model_index(self, pricings: dict[str, ModelPricing]) -> int:
        """Index prices by bare model name so a lookup needs no provider key (#16229).

        Reseller routes ("bedrock/...") and variants (":free") carry their own
        prices and must not shadow the direct one, so only bare names are
        indexed. The first entry for a name wins; the refresh passes the
        primary catalogue first.
        """
        index: dict[str, dict] = {}
        for pricing in pricings.values():
            name = pricing.model_id.lower()
            if "/" not in name and ":" not in name:
                index.setdefault(name, pricing.to_dict())
        return await self._setex_many([(_by_model_key(name), value) for name, value in index.items()])

    async def count_price_keys(self) -> int:
        """How many price keys exist, WITHOUT parsing any of them (#16230 review).

        `get_all_by_model` raises on an unparseable record, which is right for
        the snapshot mirror -- a partial catalogue installed with a fresh
        `fetched_at` is indistinguishable from a complete one. It is wrong for a
        caller that only needs to know whether the store holds anything, and
        `pricing_refresh._write_baseline_fallback` was such a caller: one poison
        record made it raise before either of its branches ran, so during a dual
        catalogue outage neither the TTL renewal nor the baseline seed happened
        and the store expired itself -- the exact outcome both branches exist to
        prevent, disabled by the safety check in front of them.

        SCAN only, same key filter as `renew_price_ttls`, so "is there anything
        to renew" and "renew it" agree by construction rather than by reading
        two similar predicates and hoping.
        """
        redis = await self._redis()
        if redis is None:
            raise ConnectionError("PricingRedisStore: no Redis client available")
        seen: set[str] = set()
        async for raw_key in redis.scan_iter(f"{_KEY_PREFIX}:*"):
            key = decode_redis_value(raw_key)
            if _is_renewable_price_key(key):
                seen.add(key)
        return len(seen)

    async def renew_price_ttls(self) -> int:
        """Re-arm the TTL on every stored price without touching its value (#16230 review).

        Prices carry a TTL of the refresh cadence plus one hour, so they survive
        exactly one missed refresh and no more. When both live catalogues fail,
        `pricing_refresh._write_baseline_fallback` deliberately writes nothing
        rather than overwriting real prices with frozen baselines -- but leaving
        them untouched is not the same as keeping them: they expire about an
        hour later and the store empties itself anyway, which is the outcome
        that rule existed to prevent.

        Renewal is `EXPIRE`, never a rewrite: values, provenance, `source` and
        `crosscheck` are all left exactly as the last successful refresh wrote
        them, so nothing here can make stale prices look newly fetched. Only
        their deadline moves.

        Returns the number of keys re-armed.
        """
        redis = await self._redis()
        if redis is None:
            return 0
        renewed = 0
        try:
            # One scan, not one per prefix: `_BY_MODEL_PREFIX` is nested under
            # `_KEY_PREFIX`, so scanning both double-counted every index key and
            # issued a redundant EXPIRE for it. Caught by this method's own test
            # asserting the count, which is why the count is returned at all.
            seen: set[str] = set()
            async for raw_key in redis.scan_iter(f"{_KEY_PREFIX}:*"):
                key = decode_redis_value(raw_key)
                if key in seen or not _is_renewable_price_key(key):
                    continue
                seen.add(key)
                if await redis.expire(raw_key, _TTL_SECONDS):
                    renewed += 1
        except Exception as exc:  # noqa: BLE001 -- best effort; the caller logs the outcome
            logger.warning("PricingRedisStore.renew_price_ttls failed partway (%d done): %s", renewed, exc)
        return renewed

    async def _setex_many(self, items: list[tuple[str, dict]]) -> int:
        """Pipeline SETEX of (key, JSON-able value) pairs; return count of successful writes."""
        count = 0
        try:
            redis = await self._redis()
            if redis is None:
                return 0
            async with redis.pipeline() as pipe:
                for key, value in items:
                    pipe.setex(key, _TTL_SECONDS, json.dumps(value))
                # raise_on_error=False collects per-command exceptions in the results list
                # rather than short-circuiting on the first failure. We then count only
                # genuine successes (True / b'OK') — Exception objects in the list are
                # not counted and are logged individually.
                results = await pipe.execute(raise_on_error=False)
            for r in results:
                if isinstance(r, Exception):
                    logger.warning("PricingRedisStore write: pipeline command failed: %s", r)
                elif r is True or r == b"OK":
                    count += 1
        except Exception as exc:
            logger.warning("PricingRedisStore write failed: %s", exc)
        return count

    async def delete_override(self, model_id: str) -> bool:
        """Remove an operator's override; the refreshed price applies again."""
        try:
            redis = await self._redis()
            if redis is None:
                return False
            return await redis.delete(_override_key(model_id)) > 0
        except Exception as exc:
            logger.warning("PricingRedisStore.delete_override failed for %s: %s", model_id, exc)
            return False

    async def get_refresh_status(self) -> dict:
        try:
            redis = await self._redis()
            if redis is None:
                return {}
            raw = await redis.get(_STATUS_KEY)
            return json.loads(raw) if raw else {}
        except Exception as exc:
            logger.warning("PricingRedisStore.get_refresh_status failed: %s", exc)
            return {}

    async def set_refresh_status(self, provider: str, success: bool, model_count: int) -> None:
        try:
            redis = await self._redis()
            if redis is None:
                return
            raw = await redis.get(_STATUS_KEY)
            status = json.loads(raw) if raw else {}
            now = datetime.now(tz=timezone.utc).isoformat()
            status[provider] = {
                "last_attempt_at": now,
                "last_refresh_at": now if success else _previous_success(status.get(provider)),
                "success": success,
                "model_count": model_count,
            }
            await redis.setex(_STATUS_KEY, _TTL_SECONDS, json.dumps(status))
        except Exception as exc:
            logger.warning("PricingRedisStore.set_refresh_status failed: %s", exc)

    async def retain_refresh_status(self, sources: set[str]) -> None:
        """Drop status records for sources no longer refreshed.

        A retired source's record would otherwise age into "stale" and hold the
        health probe at degraded forever (#16229 retired the baselines).
        """
        try:
            redis = await self._redis()
            if redis is None:
                return
            raw = await redis.get(_STATUS_KEY)
            status = json.loads(raw) if raw else {}
            kept = {name: record for name, record in status.items() if name in sources}
            if kept != status:
                await redis.setex(_STATUS_KEY, _TTL_SECONDS, json.dumps(kept))
        except Exception as exc:
            logger.warning("PricingRedisStore.retain_refresh_status failed: %s", exc)

    async def set_crosscheck(self, report: dict) -> None:
        """Store the last refresh's cross-check report for the admin status view (#16229)."""
        try:
            redis = await self._redis()
            if redis is not None:
                await redis.setex(_CROSSCHECK_KEY, _TTL_SECONDS, json.dumps(report))
        except Exception as exc:
            logger.warning("PricingRedisStore.set_crosscheck failed: %s", exc)

    async def get_crosscheck(self) -> dict:
        try:
            redis = await self._redis()
            if redis is None:
                return {}
            raw = await redis.get(_CROSSCHECK_KEY)
            return json.loads(raw) if raw else {}
        except Exception as exc:
            logger.warning("PricingRedisStore.get_crosscheck failed: %s", exc)
            return {}
