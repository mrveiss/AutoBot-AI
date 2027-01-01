# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Rate Limiting Middleware

Prevents brute force password change attempts.
Issue #635.

Delegates to the shared ``autobot_shared.rate_limiter.RateLimiter`` for the
core sliding-window logic (Issue #4460).
"""

import math
import uuid

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.rate_limiter import RateLimiter as _SharedRateLimiter
from autobot_shared.redis_client import get_async_redis_client

logger = get_logger(__name__)

# Shared delegate scoped to user rate-limit operations (Issue #4460).
# TargetedPasswordChangeRateLimiter uses Redis directly for its fixed-attempt counter
# semantics; the shared limiter is available for sliding-window checks
# elsewhere in the user_management middleware layer.
user_rate_limiter = _SharedRateLimiter(
    scope_prefix="user",
    default_tier="authenticated",
)


class RateLimitExceeded(Exception):
    """Raised when rate limit is exceeded; ``wait_minutes`` is what a caller may show to the client."""

    def __init__(self, wait_minutes: int) -> None:
        super().__init__(f"Too many attempts. Try again in {wait_minutes} minutes.")
        self.wait_minutes = wait_minutes


#: Limits on attempts as they arrive, read here so BOTH password-change policies are decided
#: in one module (#15757); user_management/password_change.py applies both (#23797). Never one each:
#: two files each holding half the policy is how the surfaces drifted apart while
#: sharing a class name.
SESSION_MAX_ATTEMPTS = env_int("AUTOBOT_PASSWORD_CHANGE_SESSION_MAX_ATTEMPTS", 5)
SESSION_WINDOW_SECONDS = env_int("AUTOBOT_PASSWORD_CHANGE_SESSION_WINDOW_SECONDS", 300)


class TargetedPasswordChangeRateLimiter:
    """Rate limits password change attempts per target user, and per calling
    actor when the actor differs from the target.

    Issue #15743: a target-only key constrains repeated attempts against one
    victim, but not a caller walking many different target ids (the admin-
    reset path, since self-service always has actor == target). Both are
    recorded when an ``actor_id`` differs from the target, but only the
    caller's own counter can refuse that caller: the target's counter is
    filled by its own mistyped passwords, which must not block a reset (#23797).
    """

    #: Env-var-backed rather than literals (#15757). STRICTER than the session
    #: limits above (5 per 300s), and deliberately so: that one guards a
    #: self-service form where a mistyped current password is the common case;
    #: this one also covers an admin resetting ANOTHER user's password, where
    #: repeated attempts against one victim -- or one caller walking many target
    #: ids -- is the threat rather than a typo (#15743).
    #:
    #: The difference between the two policies is a DECISION, recorded here rather
    #: than left implicit in two files that used to share a class name.
    MAX_ATTEMPTS = env_int("AUTOBOT_PASSWORD_CHANGE_TARGETED_MAX_ATTEMPTS", 3)
    WINDOW_SECONDS = env_int("AUTOBOT_PASSWORD_CHANGE_TARGETED_WINDOW_SECONDS", 1800)

    def _keys(self, user_id: uuid.UUID, actor_id: uuid.UUID | None) -> list[str]:
        """Redis keys to enforce for this attempt (#15743)."""
        keys = [f"password_change_attempts:{user_id}"]
        if actor_id is not None and actor_id != user_id:
            keys.append(f"password_change_attempts:by-caller:{actor_id}")
        return keys

    def _enforced_keys(self, user_id: uuid.UUID, actor_id: uuid.UUID | None) -> list[str]:
        """The keys that can refuse this caller: its own, which is the target's on self-service (#23797)."""
        keys = self._keys(user_id, actor_id)
        return keys[1:] or keys

    async def check_rate_limit(
        self,
        user_id: uuid.UUID,
        actor_id: uuid.UUID | None = None,
    ) -> tuple[bool, int]:
        """
        Check if the calling actor has exceeded the limit (on self-service, the target itself).

        Args:
            user_id: Target user id being changed
            actor_id: Caller's own id, if known (#15743)

        Returns:
            (is_allowed, attempts_remaining)

        Raises:
            RateLimitExceeded: If the enforced key is at or over the limit
        """
        redis_client = await get_async_redis_client(database="main")
        remaining = self.MAX_ATTEMPTS
        for key in self._enforced_keys(user_id, actor_id):
            attempts = await redis_client.get(key)
            current = int(attempts) if attempts else 0
            if current >= self.MAX_ATTEMPTS:
                ttl = await redis_client.ttl(key)
                raise RateLimitExceeded(max(1, math.ceil(ttl / 60)))  # never "0 minutes"
            remaining = min(remaining, self.MAX_ATTEMPTS - current)

        return True, remaining

    async def record_attempt(
        self,
        user_id: uuid.UUID,
        success: bool,
        actor_id: uuid.UUID | None = None,
    ) -> None:
        """
        Record a password change attempt against every enforced key.

        Args:
            user_id: Target user id being changed
            success: Whether the attempt succeeded
            actor_id: Caller's own id, if known (#15743)
        """
        redis_client = await get_async_redis_client(database="main")
        keys = self._keys(user_id, actor_id)
        if success:
            await redis_client.delete(*keys)
        else:
            async with redis_client.pipeline() as pipe:  # one round trip; no count is left without its expiry
                for key in keys:
                    pipe.incr(key)
                    pipe.expire(key, self.WINDOW_SECONDS)
                await pipe.execute()

        if success:
            logger.info("Cleared rate limit for user %s", user_id)
        else:
            logger.warning("Failed password change attempt for user %s", user_id)
