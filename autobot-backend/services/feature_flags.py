# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Feature Flags Service for AutoBot Access Control Rollout

Provides Redis-backed feature flag management for gradual enforcement rollout
across AutoBot's distributed, role-based infrastructure.

Features:
- DISABLED, LOG_ONLY, ENFORCED enforcement modes
- Real-time flag updates across all VMs
- Per-feature granular control
- Audit logging integration
- Performance monitoring

Usage:
    flags = await get_feature_flags()
    mode = await flags.get_enforcement_mode()

    if mode == EnforcementMode.ENFORCED:
        # Block unauthorized access
        raise HTTPException(403)
    elif mode == EnforcementMode.LOG_ONLY:
        # Log but don't block
        await audit_log("unauthorized_access", result="would_deny")
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from enum import Enum

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.redis_mixin import AsyncRedisClientMixin
from autobot_shared.redis_utils import decode_redis_value
from constants.threshold_constants import CategoryDefaults, StringParsingConstants
from services.feature_flags_cache import (
    ENDPOINT_KEY_PREFIX,
    FEATURE_FLAG_CACHE_TTL_SECONDS,
    FeatureFlagCacheMixin,
)
from services.feature_flags_stats import FeatureFlagStatsMixin
from type_defs.common import Metadata

logger = get_logger(__name__)

#: Words of ``PolicyEnforcementMode`` (security/enterprise) that are no mode here.
_SECURITY_POLICY_WORDS = frozenset({"enforce", "warn", "monitor"})


class EnforcementMode(str, Enum):
    """Access control modes for gradual rollout; ``PolicyEnforcementMode`` says how the two relate (#14882)."""

    DISABLED = "disabled"  # No enforcement, no logging
    LOG_ONLY = "log_only"  # Log violations but don't block
    ENFORCED = "enforced"  # Full enforcement, block violations

    def __eq__(self, other: object) -> bool:
        """As for any string, but a security policy's word is refused: ``"enforce"`` would read as not enforced."""
        if isinstance(other, str) and str.__str__(other) in _SECURITY_POLICY_WORDS:
            raise TypeError(f"{self!r} cannot be compared with {other!r}, a word of PolicyEnforcementMode")
        return str.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        """``str`` has its own, which would skip the check above."""
        return NotImplemented if (equal := self.__eq__(other)) is NotImplemented else not equal

    __hash__ = str.__hash__


class EnforcementModeUnavailable(RuntimeError):
    """The enforcement mode could not be read (#14010).

    Deliberately distinct from :attr:`EnforcementMode.DISABLED`. An operator
    turning enforcement off and the flag store being unreachable are different
    facts, and collapsing them into one value is how an outage silently became
    "authorization is off" platform-wide, with nothing louder than a debug line
    saying so.

    Callers that display the mode may surface this as unknown; callers that
    *gate* on it must not read it as permission.
    """


# How strictly each mode gates access, from most to least permissive. Used only
# to compare a global mode against a per-endpoint override (#15086) -- never to
# order modes for any other purpose.
_ENFORCEMENT_STRICTNESS: dict[EnforcementMode, int] = {
    EnforcementMode.DISABLED: 0,
    EnforcementMode.LOG_ONLY: 1,
    EnforcementMode.ENFORCED: 2,
}


def combine_enforcement_modes(global_mode: EnforcementMode, override: EnforcementMode | None) -> EnforcementMode:
    """Combine the global enforcement mode with a per-endpoint override (#15086).

    Precedence: the **stricter** of the two wins. An override can tighten
    enforcement above the global mode -- an operator turning ``enforced`` on for
    one endpoint while the fleet is still ``log_only`` -- but it can never
    loosen enforcement below the global mode. Letting an override relax below
    the platform-wide posture would make it a per-endpoint fail-open: the same
    class of defect as #14010 and #14866, a control that reads as protection
    while doing the opposite.

    ``override=None`` means no override is stored, or reading one failed and
    degraded to "no opinion" rather than to a value (see
    :meth:`FeatureFlags.get_endpoint_enforcement`) -- either way the global mode
    applies unchanged. This is also why a failed override read cannot yield a
    weaker mode than the global one: it never contributes a mode at all.
    """
    if override is None:
        return global_mode
    if _ENFORCEMENT_STRICTNESS[override] > _ENFORCEMENT_STRICTNESS[global_mode]:
        return override
    return global_mode


# The single Redis key the platform's whole access-control posture is read from.
# It was a literal repeated at each reader and writer; provisioning has to name
# the same key, and a fourth copy of a string is how the fourth copy drifts.
ENFORCEMENT_MODE_KEY = "feature_flag:access_control:enforcement_mode"

# The audit list recording who moved the posture and when. Named here for the
# same reason as the key above: the writer and the statistics reader both have
# to mean the same list.
ENFORCEMENT_HISTORY_KEY = "feature_flag:access_control:history"
ENFORCEMENT_HISTORY_LENGTH = 100

# Posture provisioning writes when an install has no value of its own (#14866).
# ``log_only`` is the value both issues record: #14010's acceptance criterion 4
# asks for "the ``log_only`` measurement before any flip to ``enforced``", and
# #14866 calls it "the safe first value" because every ownership check runs and
# every violation is audited while nothing that succeeds today starts being
# refused. Flipping to ``enforced`` is a separate, measured step and is
# deliberately NOT made here. Neither is the meaning of an unset key or of
# ``log_only`` changed: this makes *unset* stop being the production state, it
# does not redefine it.
PROVISIONED_ENFORCEMENT_MODE_ENV = "ACCESS_CONTROL_ENFORCEMENT_MODE"
PROVISIONED_ENFORCEMENT_MODE_DEFAULT = EnforcementMode.LOG_ONLY


def resolve_provisioned_enforcement_mode(raw: str | None = None) -> EnforcementMode:
    """Resolve the posture provisioning should write.

    Precedence: an explicit *raw* value (the provisioning entry point's
    ``--mode``), then the ``ACCESS_CONTROL_ENFORCEMENT_MODE`` environment value,
    then :data:`PROVISIONED_ENFORCEMENT_MODE_DEFAULT`.

    An unrecognised value raises instead of falling back. Quietly defaulting a
    misconfigured authorization posture is precisely the defect #14866 exists
    for, and a provisioning run that cannot honour what it was asked for must
    say so rather than write something else.
    """
    value = raw if raw is not None else os.environ.get(PROVISIONED_ENFORCEMENT_MODE_ENV, "")
    if not value or not value.strip():
        return PROVISIONED_ENFORCEMENT_MODE_DEFAULT
    try:
        return EnforcementMode(value.strip().lower())
    except ValueError as exc:
        valid = ", ".join(mode.value for mode in EnforcementMode)
        raise ValueError(f"Unrecognised enforcement mode {value!r}; expected one of: {valid}") from exc


class FeatureFlags(FeatureFlagCacheMixin, FeatureFlagStatsMixin, AsyncRedisClientMixin):
    """
    Redis-backed feature flags for access control rollout

    Uses Redis DB 5 (cache) for feature flag storage
    Supports real-time updates across distributed VMs
    """

    _redis_database = "cache"

    def __init__(self) -> None:
        """Initialize feature flags service"""
        self._cache = {}
        self._cache_ttl = FEATURE_FLAG_CACHE_TTL_SECONDS  # seconds, see feature_flags_cache
        self._last_refresh = {}

    async def get_enforcement_mode(self) -> EnforcementMode:
        """Current access control enforcement mode, cached for ``_cache_ttl`` seconds.

        An absent key resolves to :data:`PROVISIONED_ENFORCEMENT_MODE_DEFAULT`,
        the same posture the provisioning seeder writes (#14866). A failed read
        raises and is not cached.
        """
        hit, cached = self._cache_lookup(ENFORCEMENT_MODE_KEY)
        if hit:
            return cached
        mode = await self._fetch_enforcement_mode()
        self._cache_store(ENFORCEMENT_MODE_KEY, mode)
        return mode

    async def _fetch_enforcement_mode(self) -> EnforcementMode:
        """The uncached read behind :meth:`get_enforcement_mode`."""
        try:
            redis = await self._get_redis()
            mode_str = await redis.get(ENFORCEMENT_MODE_KEY)

            if mode_str:
                # Handle bytes response
                mode_str = decode_redis_value(mode_str)
                return EnforcementMode(mode_str)

            # Two statements of one default that disagree is how this control
            # came to be off everywhere: the seeder wrote log_only, the reader
            # read nothing as "off", so an install provisioning never reached
            # was indistinguishable from one deliberately disabled. log_only
            # blocks nothing -- it audits.
            if not log_once(
                logger,
                logging.INFO,
                "enforcement_default",
                "Enforcement mode not set; using the provisioned default %s",
                PROVISIONED_ENFORCEMENT_MODE_DEFAULT.value,
            ):
                logger.debug("Enforcement mode not set, using default %s", PROVISIONED_ENFORCEMENT_MODE_DEFAULT.value)
            return PROVISIONED_ENFORCEMENT_MODE_DEFAULT

        except Exception as e:
            # NOT a fail-safe: this is an authorization control, and returning
            # DISABLED here made an unreachable flag store indistinguishable
            # from a deliberate "off" (#14010). Raise so the caller decides,
            # rather than deciding "no enforcement" on its behalf.
            logger.error("Could not read enforcement mode: %s", e)
            raise EnforcementModeUnavailable(str(e)) from e

    @staticmethod
    async def _read_enforcement_mode(redis) -> EnforcementMode | None:
        """Return the mode currently stored, or ``None`` when the key is absent."""
        raw = await redis.get(ENFORCEMENT_MODE_KEY)
        raw = decode_redis_value(raw)
        return EnforcementMode(raw) if raw else None

    async def seed_enforcement_mode(
        self, mode: EnforcementMode | None = None, dry_run: bool = False
    ) -> tuple[bool, EnforcementMode]:
        """Give an install a deliberate enforcement posture without clobbering one.

        Writes *mode* only when the key is absent, with ``SET NX`` so the check
        and the write are one atomic Redis operation: two provisioning runs
        racing cannot both write, and re-provisioning never overwrites a value an
        operator set on purpose (#14866). That is the whole of the idempotency
        guarantee -- it is Redis's, not a read-then-write of ours.

        Returns ``(written, effective_mode)``.
        """
        target = mode or resolve_provisioned_enforcement_mode()
        redis = await self._get_redis()
        if redis is None:
            raise EnforcementModeUnavailable("no Redis client available to provision the enforcement mode")

        if dry_run:
            existing = await self._read_enforcement_mode(redis)
            return existing is None, existing or target

        if await redis.set(ENFORCEMENT_MODE_KEY, target.value, nx=True):
            self._cache_invalidate(ENFORCEMENT_MODE_KEY)
            logger.info("Provisioned access control enforcement mode: %s", target.value)
            return True, target

        existing = await self._read_enforcement_mode(redis)
        if existing is None:
            raise EnforcementModeUnavailable("enforcement mode was neither written nor readable")
        logger.info("Access control enforcement mode already set to %s; left unchanged", existing.value)
        return False, existing

    @staticmethod
    def _enforcement_history_entry(mode: EnforcementMode) -> str:
        """Serialise one posture change for the audit list."""
        return json.dumps(
            {
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
                "mode": mode.value,
                "changed_by": "system",
            }
        )

    @staticmethod
    def _report_enforcement_write(mode: EnforcementMode, results: list) -> bool:
        """Say whether the posture changed, and name the half that did not.

        ``True`` means one thing only: :data:`ENFORCEMENT_MODE_KEY` now holds
        *mode*. Reporting a write that landed as a failure is the defect this
        replaces (#15089), so a lost audit entry is logged loudly and does not
        turn a change that happened into a reported failure.
        """
        if not results or isinstance(results[0], Exception):
            reason = results[0] if results else "Redis returned no result for the mode write"
            logger.error("Failed to set enforcement mode: %s", reason)
            return False

        history_errors = [result for result in results[1:] if isinstance(result, Exception)]
        if history_errors:
            # Redis applies the remainder of a MULTI when one command errors,
            # so the posture did move even though its record did not.
            logger.error(
                "Enforcement mode set to %s, but its change history was not recorded: %s",
                mode.value,
                history_errors[0],
            )
            return True

        logger.info("Enforcement mode set to: %s", mode.value)
        return True

    async def set_enforcement_mode(self, mode: EnforcementMode) -> bool:
        """Set the access control enforcement mode, with its audit entry.

        The posture and the record of who moved it are issued as one
        ``MULTI``/``EXEC``. Before #15089 they were three awaits in a row and
        the second reached for a ``_redis`` attribute the async client does not
        have, so every call wrote the key, raised, and returned ``False`` -- the
        admin API answered 500 for a change that had in fact happened, and the
        audit trail was never written at all.

        One dispatched operation is what removes that shape structurally: an
        exception while the commands are being queued now happens before ``EXEC``
        and therefore before anything is written, so ``False`` genuinely means
        the posture is unchanged. It cannot be reintroduced by a later edit
        moving a line between two writes, because there are no longer two.

        Returns:
            ``True`` when :data:`ENFORCEMENT_MODE_KEY` holds *mode* afterwards.
        """
        try:
            redis = await self._get_redis()
            if redis is None:
                logger.error("Failed to set enforcement mode: no Redis client available")
                return False

            pipe = redis.pipeline(transaction=True)
            pipe.set(ENFORCEMENT_MODE_KEY, mode.value)
            pipe.lpush(ENFORCEMENT_HISTORY_KEY, self._enforcement_history_entry(mode))
            pipe.ltrim(ENFORCEMENT_HISTORY_KEY, 0, ENFORCEMENT_HISTORY_LENGTH - 1)
            results = await pipe.execute(raise_on_error=False)

            return self._report_enforcement_write(mode, results)

        except Exception as e:
            # Nothing reached EXEC, so nothing was written: False is the truth.
            logger.error("Failed to set enforcement mode: %s", e)
            return False
        finally:
            # Whatever happened, the next read in this process asks Redis.
            self._cache_invalidate(ENFORCEMENT_MODE_KEY)

    async def get_endpoint_enforcement(self, endpoint: str) -> EnforcementMode | None:
        """
        Get enforcement mode for specific endpoint (allows per-endpoint control),
        cached for ``_cache_ttl`` seconds. "No override" is cached; a failed read
        is not.

        Args:
            endpoint: API endpoint path

        Returns:
            EnforcementMode if set for endpoint, None to use global mode
        """
        key = f"{ENDPOINT_KEY_PREFIX}{endpoint}"
        hit, cached = self._cache_lookup(key)
        if hit:
            return cached
        try:
            redis = await self._get_redis()
            mode_str = await redis.get(key)
            mode_str = decode_redis_value(mode_str)
            mode = EnforcementMode(mode_str) if mode_str else None  # None: use global mode
        except Exception as e:
            logger.error("Failed to get endpoint enforcement for %s: %s", endpoint, e)
            return None
        self._cache_store(key, mode)
        return mode

    async def set_endpoint_enforcement(self, endpoint: str, mode: EnforcementMode | None) -> bool:
        """
        Set enforcement mode for specific endpoint

        Args:
            endpoint: API endpoint path
            mode: Enforcement mode (None to remove override)

        Returns:
            True if successful
        """
        key = f"{ENDPOINT_KEY_PREFIX}{endpoint}"
        try:
            redis = await self._get_redis()

            if mode is None:
                # Remove endpoint override
                await redis.delete(key)
                logger.info("Removed enforcement override for %s", endpoint)
            else:
                # Set endpoint override
                await redis.set(key, mode.value)
                logger.info("Set %s enforcement to: %s", endpoint, mode.value)

            return True

        except Exception as e:
            logger.error("Failed to set endpoint enforcement: %s", e)
            return False
        finally:
            self._cache_invalidate(key)

    async def get_feature(self, feature_name: str, default: bool = False) -> bool:
        """
        Get boolean feature flag

        Args:
            feature_name: Feature flag name
            default: Default value if not set

        Returns:
            Feature flag value
        """
        try:
            redis = await self._get_redis()
            key = f"feature_flag:{feature_name}"
            value = await redis.get(key)

            if value is None:
                return default

            value = decode_redis_value(value)

            return value.lower() in StringParsingConstants.TRUTHY_STRING_VALUES

        except Exception as e:
            logger.error("Failed to get feature flag %s: %s", feature_name, e)
            return default

    async def set_feature(self, feature_name: str, enabled: bool) -> bool:
        """
        Set boolean feature flag

        Args:
            feature_name: Feature flag name
            enabled: Enable or disable feature

        Returns:
            True if successful
        """
        try:
            redis = await self._get_redis()
            key = f"feature_flag:{feature_name}"
            await redis.set(key, "true" if enabled else "false")

            logger.info("Feature flag %s set to: %s", feature_name, enabled)
            return True

        except Exception as e:
            logger.error("Failed to set feature flag %s: %s", feature_name, e)
            return False

    async def get_feature_override(self, feature_name: str) -> bool | None:
        """
        Read a feature flag without applying a default (GH#12820).

        :meth:`get_feature` cannot distinguish "explicitly set to false" from "never
        set", which is exactly the difference between an operator turning something
        off and simply not having an opinion. Callers that must show whether an
        override exists — and offer to clear it — need the unset case back.

        Args:
            feature_name: Feature flag name

        Returns:
            The stored boolean, or None when no override is stored.
        """
        try:
            redis = await self._get_redis()
            value = await redis.get(f"feature_flag:{feature_name}")

            if value is None:
                return None

            value = decode_redis_value(value)

            return value.lower() in StringParsingConstants.TRUTHY_STRING_VALUES

        except Exception as e:
            logger.error("Failed to read feature flag override %s: %s", feature_name, e)
            return None

    async def clear_feature(self, feature_name: str) -> bool:
        """
        Remove a feature flag override so its caller-supplied default applies again.

        The service could set a flag but never unset one, which made "revert to
        default" impossible to express (GH#12820).

        Args:
            feature_name: Feature flag name

        Returns:
            True if the key was removed or already absent.
        """
        try:
            redis = await self._get_redis()
            await redis.delete(f"feature_flag:{feature_name}")

            logger.info("Feature flag %s override cleared", feature_name)
            return True

        except Exception as e:
            logger.error("Failed to clear feature flag %s: %s", feature_name, e)
            return False

    async def get_rollout_statistics(self) -> Metadata:
        """
        Get rollout statistics and metrics

        Returns:
            Dictionary with rollout statistics
        """
        try:
            redis = await self._get_redis()

            # Get current mode
            mode = await self.get_enforcement_mode()

            # Get and parse change history (Issue #315 - uses helper)
            history_raw = await redis.lrange(ENFORCEMENT_HISTORY_KEY, 0, 9)
            history = self._parse_history_entries(history_raw)

            endpoint_overrides = await self._collect_endpoint_overrides(redis)

            return {
                "current_mode": mode.value,
                "history": history,
                "endpoint_overrides": endpoint_overrides,
                "total_endpoints_configured": len(endpoint_overrides),
            }

        except Exception as e:
            logger.error("Failed to get rollout statistics: %s", e)
            return {
                "error": "Failed to retrieve rollout statistics",
                "current_mode": CategoryDefaults.UNKNOWN,
            }

    async def clear_all_flags(self) -> bool:
        """
        Clear all feature flags (emergency reset)

        Returns:
            True if successful
        """
        try:
            redis = await self._get_redis()

            # Get all feature flag keys
            cursor = 0
            deleted = 0
            while True:
                cursor, keys = await redis.scan(cursor, match="feature_flag:*", count=100)
                if keys:
                    deleted += await redis.delete(*keys)
                if cursor == 0:
                    break

            logger.warning("Cleared %s feature flags", deleted)
            return True

        except Exception as e:
            logger.error("Failed to clear feature flags: %s", e)
            return False
        finally:
            self._cache_invalidate()


# Global feature flags instance
_feature_flags: FeatureFlags | None = None
_flags_lock = asyncio.Lock()


async def get_feature_flags() -> FeatureFlags:
    """Get or create global feature flags instance"""
    global _feature_flags

    # Lock-free once the singleton exists (#18998); the lock only guards creation.
    flags = _feature_flags
    if flags is not None:
        return flags

    async with _flags_lock:
        if _feature_flags is None:
            _feature_flags = FeatureFlags()
            logger.info("Feature flags service initialized")
        return _feature_flags
