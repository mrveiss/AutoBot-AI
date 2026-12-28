# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Async engine and session plumbing shared by both user-management services (#22559).

The backend and the SLM each used to carry their own copy of the pooled-engine
construction, the lazy double-checked singleton, the dispose/fork reset, the
startup retry and the health check. This module is the one home; each service keeps
only what is its own: which URL to connect to and its public accessors.

No service config is read here. The registered ``AUTOBOT_DB_*`` limits, the same for
both services, are the only values taken from the environment.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Awaitable, Callable, Literal, TypedDict

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from autobot_shared.env_utils import env_registered
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import first_time, rearm_once
from autobot_shared.ssot_config import database_pool_settings

logger = get_logger(__name__)

# #10491: command_timeout bounds pool_pre_ping so a WSL-dropped idle connection fails
# fast instead of hanging ~30s on the dead socket. Env-backed, not a literal (#23391).
_DRIVER_TIMEOUT_SECONDS = env_registered("AUTOBOT_DB_DRIVER_TIMEOUT_SECONDS", positive_finite=True)

# Startup retry for a database that is still coming up (#12293, #23429), and how long a health check may take.
_INIT_MAX_ATTEMPTS = env_registered("AUTOBOT_DB_INIT_MAX_ATTEMPTS")
_INIT_RETRY_DELAY_SECONDS = env_registered("AUTOBOT_DB_INIT_RETRY_DELAY_SECONDS")
_HEALTH_TIMEOUT_SECONDS = env_registered("AUTOBOT_USERS_DB_HEALTH_TIMEOUT_SECONDS", positive_finite=True)

#: Both services' sessions (#23430). ``autoflush`` is off: a service writes when it calls ``flush()``, so a query
#: never sends a half-built change to the database. ``expire_on_commit`` is off: a row stays readable after commit.
_SESSION_OPTIONS = {"expire_on_commit": False, "autoflush": False}

# PostgreSQL SQLSTATEs that signal a permanent credential / config fault where
# retrying can never succeed (#12293):
#   Class 28  -- invalid authorization specification (28P01 = invalid_password)
#   3D000     -- invalid_catalog_name (target database does not exist)
_PERMANENT_PG_SQLSTATES = frozenset({"3D000"})
_PERMANENT_PG_SQLSTATE_CLASSES = ("28",)
_PERMANENT_PG_ERROR_NAMES = frozenset(
    {
        "InvalidPasswordError",
        "InvalidAuthorizationSpecificationError",
        "InvalidCatalogNameError",
    }
)


def create_pooled_engine(url: str, *, echo: bool = False) -> AsyncEngine:
    """The pooled asyncpg engine: pool sizes from SSOT config (#2860), pre-ping on."""
    pool = database_pool_settings()
    return create_async_engine(
        url,
        echo=echo,
        pool_size=pool["pool_size"],
        max_overflow=pool["max_overflow"],
        pool_recycle=pool["pool_recycle"],
        pool_timeout=pool["pool_timeout"],
        pool_pre_ping=True,
        connect_args={"timeout": _DRIVER_TIMEOUT_SECONDS, "command_timeout": _DRIVER_TIMEOUT_SECONDS},
    )


class LazyEngine:
    """One lazily built engine plus its session maker, safe to first-touch from any thread.

    ``threading.Lock`` is required (#2854): the synchronous getters are called from
    thread-pool workers (startup hooks) as well as the main asyncio thread.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engine: AsyncEngine | None = None
        self._maker: async_sessionmaker[AsyncSession] | None = None

    def engine(self, build: Callable[[], AsyncEngine]) -> AsyncEngine:
        """The engine, built by ``build()`` on first use (double-checked locking)."""
        if self._engine is None:
            with self._lock:
                if self._engine is None:
                    self._engine = build()
        return self._engine

    def session_maker(
        self, build: Callable[[], AsyncEngine], **maker_options: object
    ) -> async_sessionmaker[AsyncSession]:
        """The session maker bound to this engine: the shared options, plus ``maker_options``, set on first build."""
        if self._maker is None:
            engine = self.engine(build)  # outside the lock: the lock is not reentrant
            with self._lock:
                # A dispose or fork reset between the two steps must not cache a maker on a dead engine.
                if self._maker is None and self._engine is engine:
                    self._maker = async_sessionmaker(
                        bind=engine, class_=AsyncSession, **{**_SESSION_OPTIONS, **maker_options}
                    )
            if self._maker is None:
                return self.session_maker(build, **maker_options)
        return self._maker

    async def dispose(self) -> bool:
        """Dispose the engine and drop BOTH it and its maker; True when an engine existed.

        Dropping the maker too matters: one left behind stays bound to the disposed engine.
        """
        with self._lock:
            engine, self._engine, self._maker = self._engine, None, None
        if engine is None:
            return False
        await engine.dispose()
        return True

    def reset_after_fork(self) -> bool:
        """Forget the engine inherited from a parent process (#20887); True when one existed.

        Synchronous on purpose: disposing needs a loop, and the inherited connections belong
        to the parent's sockets and loop. ``close=False`` discards them without touching
        those sockets. The lock is REPLACED, never acquired: the fork may have copied it held
        by a parent thread that does not exist in the child, and acquiring it would hang.
        """
        engine = self._engine
        self._engine = None
        self._maker = None
        self._lock = threading.Lock()
        if engine is not None:
            engine.sync_engine.dispose(close=False)
        return engine is not None


@asynccontextmanager
async def isolated_session_factory(url: str) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """A session factory on a private, unpooled engine, disposed on exit (#18094).

    For one-shot work on a short-lived event loop outside the app's own loop: pooled
    connections are bound to the loop that opened them and would be dead for the next user.
    """
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


def is_permanent_db_error(exc: BaseException) -> bool:
    """True when a DB connection error is a permanent credential / authorization /
    missing-database fault that retrying cannot fix (#12293).

    Walks the full exception chain (``__cause__`` / ``__context__`` / SQLAlchemy ``orig``)
    to reach the underlying asyncpg error and inspects its SQLSTATE.
    """
    seen: set[int] = set()
    stack: list[BaseException | None] = [exc]
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if _is_permanent(current):
            return True
        stack.extend((current.__cause__, current.__context__, getattr(current, "orig", None)))
    return False


def _is_permanent(error: BaseException) -> bool:
    """Whether this one exception (not its chain) is a permanent PostgreSQL fault."""
    sqlstate = getattr(error, "sqlstate", None) or getattr(error, "pgcode", None)
    if isinstance(sqlstate, str) and (
        sqlstate in _PERMANENT_PG_SQLSTATES or sqlstate.startswith(_PERMANENT_PG_SQLSTATE_CLASSES)
    ):
        return True
    return type(error).__name__ in _PERMANENT_PG_ERROR_NAMES


def _raise_if_permanent(exc: Exception, target: str, role: str, level: int) -> None:
    """Fail fast on a credential / authorization fault: retrying can never help (#12293)."""
    if not is_permanent_db_error(exc):
        return
    logger.log(
        level,
        "PostgreSQL rejected the service's credentials -- permanent misconfiguration, "
        "retrying will NOT help. Target: postgresql://%s (asyncpg). Underlying error: %s: %s. "
        "Likely fix: the password for DB role '%s' is stale or wrong -- update the service's "
        "database password setting to match the database, then restart (see #12293, #12297).",
        target,
        type(exc).__name__,
        exc,
        role,
    )
    raise RuntimeError(
        f"PostgreSQL credential/authorization misconfiguration for role '{role}' at {target}: {type(exc).__name__}"
    ) from exc


def _raise_if_exhausted(exc: Exception, attempt: int, max_attempts: int, delay: float, target: str, level: int) -> None:
    """Give up with one clear signal once the bounded attempts are spent (#12293)."""
    if attempt < max_attempts:
        return
    logger.log(
        level,
        "PostgreSQL unreachable at %s after %d bounded attempt(s) ~%.1fs apart. Giving up "
        "with a clear signal instead of looping silently (#12293). Last error: %s: %s. "
        "Likely fix: ensure PostgreSQL is running and reachable, then restart.",
        target,
        max_attempts,
        delay,
        type(exc).__name__,
        exc,
    )
    raise RuntimeError(
        f"PostgreSQL unreachable at {target} after {max_attempts} attempt(s): {type(exc).__name__}"
    ) from exc


async def verify_with_retry(
    verify: Callable[[], Awaitable[None]],
    *,
    target: str,
    role: str,
    max_attempts: int,
    delay: float,
    level: int = logging.CRITICAL,
) -> None:
    """Run ``verify`` until it succeeds: bounded retry for transient faults only (#12293).

    A permanent credential fault raises ``RuntimeError`` on the first attempt; a transient
    one is retried ``max_attempts`` times ``delay`` seconds apart, then raises the same type.
    ``target`` is a password-free ``user@host:port/db`` string, safe to log. ``level`` is that of the
    final failure line: a database the service can run without is no critical fault.
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts must be >= 1, got {max_attempts}")
    for attempt in range(1, max_attempts + 1):
        try:
            await verify()
            logger.info("PostgreSQL connection verified successfully (attempt %d)", attempt)
            return
        except Exception as exc:
            _raise_if_permanent(exc, target, role, level)
            _raise_if_exhausted(exc, attempt, max_attempts, delay, target, level)
            logger.warning(
                "PostgreSQL not ready at %s (attempt %d/%d) -- transient, retrying in %.1fs: %s: %s",
                target,
                attempt,
                max_attempts,
                delay,
                type(exc).__name__,
                exc,
            )
            await asyncio.sleep(delay)


async def _select_one(engine: AsyncEngine) -> None:
    """Open one connection and run ``SELECT 1``; raises the driver's own error."""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def verify_engine(engine: AsyncEngine, *, level: int = logging.CRITICAL) -> None:
    """Wait at startup until the engine's database answers, through ``verify_with_retry`` (#23429)."""
    url = engine.url
    await verify_with_retry(
        lambda: _select_one(engine),
        target=f"{url.username}@{url.host}:{url.port}/{url.database}",
        role=url.username or "",
        max_attempts=_INIT_MAX_ATTEMPTS,
        delay=_INIT_RETRY_DELAY_SECONDS,
        level=level,
    )


class UsersDatabaseHealth(TypedDict):
    """What a users-database health check found; the one shape for the backend and the SLM (#23431)."""

    status: Literal["healthy", "unhealthy", "disabled"]
    #: The class of the failure only: health answers are public, and a driver message can name hosts and roles.
    error: str | None
    #: The connection pool's counts; empty when there is no usable pool.
    pool: dict[str, int]


#: This deployment mode has no users database.
DATABASE_DISABLED: UsersDatabaseHealth = {"status": "disabled", "error": None, "pool": {}}


def _pool_counts(pool: Any) -> dict[str, int]:
    """The counts of a queue pool; a ``NullPool`` keeps no connections, so it has none.

    A queue pool counts its overflow from minus its size, so a negative one means that there is none.
    """
    if not hasattr(pool, "checkedout"):
        return {}
    return {"size": pool.size(), "in_use": pool.checkedout(), "overflow": max(0, pool.overflow())}


async def users_database_health(get_engine: Callable[[], AsyncEngine], name: str) -> UsersDatabaseHealth:
    """Ask the database once, within the registered limit; never raises. A lasting failure is logged once."""
    key = f"users-database-health:{name}"
    try:
        engine = get_engine()
        await asyncio.wait_for(_select_one(engine), timeout=_HEALTH_TIMEOUT_SECONDS)
    except Exception as exc:
        if first_time(__name__, key):
            logger.warning("%s database health check failed: %s", name, type(exc).__name__)
        return {"status": "unhealthy", "error": type(exc).__name__, "pool": {}}
    rearm_once(__name__, key)
    return {"status": "healthy", "error": None, "pool": _pool_counts(engine.pool)}
