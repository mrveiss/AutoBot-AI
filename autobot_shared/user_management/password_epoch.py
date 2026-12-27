# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Password-change token revocation, shared by both backends (#12924).

Changing a password must stop the sessions that were opened with the old one.
Neither backend actually did that:

- **autobot-backend** called ``SessionService.invalidate_user_sessions`` on
  password change, which writes blacklist entries to Redis — but
  ``is_token_blacklisted`` has **zero production callers**, and the backend's
  token extraction (``auth_middleware._extract_user_from_jwt``) is synchronous
  so it cannot await a Redis lookup at all. The control was inert.
- **autobot-slm-backend** has a working per-token JTI denylist that *is*
  checked on the async decode path, but nothing triggered it on password
  change, and there is no user→JTI index to revoke a user's other sessions
  with.

Per the owner's 2026-08-01 decision this uses an **epoch check** rather than
per-token bookkeeping: record when a subject's password last changed, and
reject any token issued before that moment. One write invalidates every
outstanding token for that subject at once — no index to maintain, no TTL
bookkeeping per token, and it behaves identically on both backends.

**Keyed by token subject, not user id.** Both backends put the username in
``sub``, and the backend has *two* password-change paths — the config-based
self-service endpoint in ``api/auth.py`` (which only knows a username) and the
database-backed ``UserService.change_password`` (which knows a UUID). Keying on
the subject is the one identifier both paths and both backends share.

**Failure policy: fail closed** (#16411, owner decision 2026-09-12; the SLM's
rule since #16387). If Redis cannot answer, ``get_password_epoch`` raises
:class:`RevocationCheckUnavailable` rather than reporting "not revoked", and
both callers deny the token with a 401. A token that may be revoked is never
honoured; the accepted cost is that a Redis outage takes login down with it.
A marker or a token ``iat`` that is not an integer is treated the same way
(#16422): the check cannot place the token against the epoch, so it denies.

**Tokens minted before this shipped have no ``iat``** and are treated as not
revoked, so deploying this does not sign everyone out. They age out naturally
at their own ``exp``; #12924's window closes as soon as they do.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from redis.exceptions import RedisError

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.membership_epoch import MEMBERSHIP_EPOCH_BUMP_ATTEMPTS, MEMBERSHIP_EPOCH_BUMP_BACKOFF_SECONDS
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_constants import TTL_1_HOUR, TTL_24_HOURS

logger = get_logger(__name__)

#: Redis key prefix for the per-subject password-change epoch.
#: nosec B105 — this is a Redis key namespace, not a credential. bandit flags
#: it only because the constant name contains "PASSWORD".
PASSWORD_EPOCH_PREFIX = "auth:pwd_epoch:"  # nosec B105

#: Lifetime of a backend login token (``AuthenticationMiddleware.jwt_expiry_hours`` is derived from it).
LOGIN_TOKEN_LIFETIME_SECONDS = TTL_24_HOURS

#: How long past its ``exp`` ``/auth/refresh`` still accepts a token (``api/auth.py`` reads it).
REFRESH_GRACE_SECONDS = TTL_1_HOUR

#: Slack on top of the two above for clock skew between the node that wrote the marker and the one that reads it.
EPOCH_MARGIN_SECONDS = TTL_1_HOUR

#: How long an epoch marker is kept. It has to outlive the longest-lived token that could predate it,
#: and a token is usable -- and refreshable into a new one -- until its ``exp`` plus the refresh grace
#: (#20443). A marker that expired earlier would let that token mint a fresh one. Derived from the
#: constants that govern those two, so the three cannot drift apart.
PASSWORD_EPOCH_TTL_SECONDS = LOGIN_TOKEN_LIFETIME_SECONDS + REFRESH_GRACE_SECONDS + EPOCH_MARGIN_SECONDS


#: What a store that cannot answer raises: the client's own errors plus the
#: connection and timeout errors it can surface. Deliberately not ``Exception``
#: -- a bug in this module must surface as itself, not pass for an outage.
_STORE_FAILURES = (asyncio.TimeoutError, OSError, RedisError)


class RevocationCheckUnavailable(ConnectionError):
    """The check reached no verdict, so revocation cannot be ruled out (#16411, #16422).

    A ``ConnectionError`` so the SLM, which catches the store failures around
    this check and denies with a 401 (#16387), treats it exactly as it treats
    the client's own errors -- never as a 500.
    """


class MalformedTokenClaims(ValueError):
    """The token's own ``iat`` cannot be read: a bad CREDENTIAL, not an unavailable store (#18892).

    Retrying can never fix it, so callers answer 401 (invalid token) -- never the
    retryable 503 that :class:`RevocationCheckUnavailable` maps to.
    """


#: Raises the stored epoch to ARGV[1] and never lowers it, refreshing the TTL either way (#20443).
#: A plain SETEX let an earlier-dated write (a password change at T after a deactivation at T+1)
#: lower the epoch and revive the tokens in between; the SLM table does the same with ``greatest``.
#: An unreadable stored value is replaced, since it revokes nothing the new epoch does not.
_RAISE_EPOCH_LUA = """
local current = tonumber(redis.call('GET', KEYS[1]))
if current == nil or tonumber(ARGV[1]) > current then
    redis.call('SET', KEYS[1], ARGV[1])
end
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1
"""


def _epoch_key(subject: str) -> str:
    """Redis key holding the password-change epoch for *subject*."""
    return f"{PASSWORD_EPOCH_PREFIX}{subject}"


async def _epoch_store():
    """The Redis client the check reads, or :class:`RevocationCheckUnavailable`."""
    try:
        redis = await get_async_redis_client()
    except _STORE_FAILURES as exc:
        raise RevocationCheckUnavailable(f"no Redis client ({type(exc).__name__})") from exc
    if redis is None:
        raise RevocationCheckUnavailable("no Redis client")
    return redis


# #18663: a process may keep the epoch in its own durable store instead of Redis. The SLM
# does (services/password_epoch_store.py): it deploys Redis, so it must not need it. The
# rule below and its fail-closed handling are the same whichever store answers; the
# override must keep the contract -- get raises RevocationCheckUnavailable when it cannot
# answer, set returns None (logged) when it could not record. Default: Redis.
_store_override: tuple[Callable[[str], Awaitable[int | None]], Callable[..., Awaitable[int | None]]] | None = None


def use_epoch_store(
    *, get_epoch: Callable[[str], Awaitable[int | None]], set_epoch: Callable[..., Awaitable[int | None]]
) -> None:
    """Route this process's epoch reads and writes to another store (#18663)."""
    global _store_override
    _store_override = (get_epoch, set_epoch)


def reset_epoch_store() -> None:
    """Back to the default (Redis) store -- for tests and teardown (#18663)."""
    global _store_override
    _store_override = None


async def set_password_epoch(subject: str, *, now: int | None = None, in_redis: bool = False) -> int | None:
    """Mark *subject*'s password as changed now, revoking older tokens.

    Returns the epoch written, or ``None`` if Redis was unavailable — in which
    case **no revocation happened** and the caller should treat the password
    change as not having invalidated other sessions.

    Args:
        subject: The token subject (``sub`` claim) whose sessions to revoke.
        now: Override for the epoch timestamp, for tests.
        in_redis: Write to Redis even when this process routes epochs elsewhere (#20443). A
            service that manages accounts whose tokens another process verifies against Redis
            (the SLM managing the backend's users) must write where those tokens are checked.
    """
    if _store_override is not None and not in_redis:
        return await _store_override[1](subject, now=now)
    epoch = int(time.time()) if now is None else now

    redis = await get_async_redis_client()
    if redis is None:
        logger.error(
            "password epoch NOT recorded for subject=%s — Redis unavailable; "
            "tokens issued before this password change remain valid",
            subject,
        )
        return None

    try:
        await redis.eval(_RAISE_EPOCH_LUA, 1, _epoch_key(subject), str(epoch), str(PASSWORD_EPOCH_TTL_SECONDS))
    except Exception as exc:
        logger.error(
            "password epoch NOT recorded for subject=%s: %s — tokens issued "
            "before this password change remain valid",
            subject,
            describe_failure(exc),
        )
        return None

    logger.info("Password epoch recorded for subject=%s: its earlier tokens are revoked", subject)
    return epoch


async def get_password_epoch(subject: str, *, in_redis: bool = False) -> int | None:
    """Return *subject*'s password-change epoch, or None if none is recorded.

    ``in_redis`` reads Redis even when this process routes epochs elsewhere (#20446): a process
    that verifies tokens of accounts another process manages must read where those accounts'
    markers are written (the SLM checking the backend's users' tokens).

    Raises:
        RevocationCheckUnavailable: Redis could not answer (#16411), or the
            stored marker is not an integer (#16422).
    """
    if _store_override is not None and not in_redis:
        return await _store_override[0](subject)
    redis = await _epoch_store()
    try:
        raw = await redis.get(_epoch_key(subject))
    except _STORE_FAILURES as exc:
        raise RevocationCheckUnavailable(f"epoch lookup failed ({type(exc).__name__})") from exc

    if raw is None:
        return None

    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise RevocationCheckUnavailable("epoch marker is not an integer") from exc


async def is_token_revoked_by_password_change(claims: dict, *, in_redis: bool = False) -> bool:
    """True if *claims* describe a token issued before its subject's password change.

    ``in_redis`` is passed to :func:`get_password_epoch`.

    Returns ``False`` when the subject is unknown or the token carries no
    ``iat`` -- see the module docstring for why.

    Raises:
        RevocationCheckUnavailable: Redis could not answer (#16411), or the
            marker is not an integer (#16422). The token may be revoked, so
            every caller must deny it (503, #18892).
        MalformedTokenClaims: the token's ``iat`` is not an integer; deny with 401.
    """
    # Backend login tokens carry the username in ``username`` and no ``sub``; SLM tokens use ``sub`` (#19061).
    subject = claims.get("sub") or claims.get("username")
    if not subject:
        return False

    issued_at = claims.get("iat")
    if issued_at is None:
        # Pre-#12924 token: no way to place it relative to the epoch.
        return False

    try:
        issued_at = int(issued_at)
    except (TypeError, ValueError) as exc:
        # An unreadable iat cannot be placed against any epoch, so the token is
        # denied whether or not its subject has a marker (#16422). It is checked
        # before any store lookup, and is a 401 (#18892), not a store outage.
        raise MalformedTokenClaims("token iat is not an integer") from exc

    epoch = await get_password_epoch(str(subject), in_redis=in_redis)
    if epoch is None:
        return False

    if issued_at < epoch:
        # The stored epoch and the token's iat stay out of logs (#16422); the subject alone says which account.
        logger.warning("Token for subject=%s rejected: issued before its last password change", subject)
        return True

    return False


#: Seconds a deactivation epoch lies ahead of the clock, so a token minted in the second the
#: account is deactivated (``iat >= epoch`` otherwise) is revoked too (#20443). Not used for a
#: password change: that user signs straight back in, and the new token must pass.
DEACTIVATION_EPOCH_LEAD_SECONDS = 1


class PasswordEpochWriteError(RuntimeError):
    """A revocation epoch could not be recorded after the change it revokes committed (#20443).

    The deactivation or deletion is durable, so the caller must learn that the account's earlier
    tokens were not revoked: raised from a post-commit callback it surfaces as ``PostCommitCallbackError``.
    """


async def record_password_epoch(subject: str, *, lead_seconds: int = 0, in_redis: bool = False) -> int:
    """Record the epoch, retrying a bounded number of times with backoff; raise when it never lands (#20443).

    The same tries and backoff as ``bump_membership_epoch``. The clock is read on every try, so a
    late success still revokes a token minted while the store was down. Each failed try is logged
    by ``set_password_epoch``; there is no outbox, so a final failure leaves the tokens live until
    they expire and is reported to the caller.
    """
    delay = MEMBERSHIP_EPOCH_BUMP_BACKOFF_SECONDS
    for attempt in range(1, MEMBERSHIP_EPOCH_BUMP_ATTEMPTS + 1):
        try:
            epoch = await set_password_epoch(subject, now=int(time.time()) + lead_seconds, in_redis=in_redis)
        except Exception as exc:  # re-raised as PasswordEpochWriteError on the last try
            logger.error(
                "password epoch write for subject=%s raised (try %s): %s", subject, attempt, describe_failure(exc)
            )
            epoch = None
        if epoch is not None:
            return epoch
        if attempt < MEMBERSHIP_EPOCH_BUMP_ATTEMPTS:
            await asyncio.sleep(delay)
            delay *= 2
    raise PasswordEpochWriteError(f"password epoch not recorded for subject={subject}: earlier tokens stay valid")


@dataclass(frozen=True)
class PasswordEpochMark:
    """A queueable post-commit epoch write; equal for one subject, so a transaction queues it once (#20443).

    The epoch is read from the clock when it runs, after the commit: a login between the write
    and the commit gets ``iat < epoch`` and is revoked with the rest, and a transaction that never
    commits revokes nothing. A store that cannot record is retried, then raises
    :class:`PasswordEpochWriteError`: the commit stands and the caller gets ``PostCommitCallbackError``.
    """

    subject: str
    lead_seconds: int = 0
    in_redis: bool = False

    async def __call__(self) -> int:
        return await record_password_epoch(self.subject, lead_seconds=self.lead_seconds, in_redis=self.in_redis)


#: Members whose marker is written at once by :class:`MembersPasswordEpochMark` (env-backed). Bounds the
#: store's concurrent writes and the tasks alive, whatever the organisation's size (#20443).
MEMBER_EPOCH_WRITE_CONCURRENCY = env_int_clamped("AUTOBOT_MEMBER_EPOCH_WRITE_CONCURRENCY", 10, 1, 100)


@dataclass(frozen=True)
class MembersPasswordEpochMark:
    """A queueable post-commit write of one epoch mark per username: an organisation's members (#20443).

    Each member's write is its own :class:`PasswordEpochMark`, so the retry belongs to that member.
    They run in batches of ``MEMBER_EPOCH_WRITE_CONCURRENCY``, and every one runs even when another
    fails. When any did, one :class:`PasswordEpochWriteError` names how many (not who: each failed
    write already logged its subject), which the session scope reports as ``PostCommitCallbackError``
    with the commit standing. Returns how many were recorded.
    """

    subjects: tuple[str, ...]
    lead_seconds: int = 0
    in_redis: bool = False

    async def __call__(self) -> int:
        failed = 0
        for start in range(0, len(self.subjects), MEMBER_EPOCH_WRITE_CONCURRENCY):
            batch = self.subjects[start : start + MEMBER_EPOCH_WRITE_CONCURRENCY]
            marks = (PasswordEpochMark(name, self.lead_seconds, self.in_redis)() for name in batch)
            failed += sum(isinstance(r, BaseException) for r in await asyncio.gather(*marks, return_exceptions=True))
        if failed:
            raise PasswordEpochWriteError(
                f"password epoch not recorded for {failed} of {len(self.subjects)} members: "
                "their earlier tokens stay valid"
            )
        return len(self.subjects)
