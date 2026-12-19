# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
PostgreSQL Database Connection Utilities

Provides async SQLAlchemy session management with connection pooling.
Follows the canonical client pattern established by Redis utilities.
Pool sizes are coordinated via SSOT config (#2860).
"""

import asyncio  # noqa: F401  # test_init_database_crashloop patches db.asyncio.sleep (the retry sleeps in shared)
import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from autobot_shared.db_session import async_session_scope
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management import database as shared_db
from config import config_manager
from user_management.config import get_deployment_config

logger = get_logger(__name__)

# Singleton engine + session factory (shared lazy holder, #22559)
_holder = shared_db.LazyEngine()


def _env_int(name: str, default: int, minimum: int) -> int:
    """Parse a positive-integer env var, falling back safely on garbage (#12293)."""
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        logger.warning("Invalid %s — using default %d", name, default)
        return default


def _env_float(name: str, default: float, minimum: float) -> float:
    """Parse a non-negative-float env var, falling back safely on garbage (#12293)."""
    try:
        return max(minimum, float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        logger.warning("Invalid %s — using default %s", name, default)
        return default


# Issue #12293: Bounded startup retry for *transient* DB unavailability (e.g. the
# database container is still coming up). Permanent credential/authorization
# faults fail fast with zero retries. Tunable via env -- never hardcoded.
_DB_INIT_MAX_ATTEMPTS = _env_int("AUTOBOT_DB_INIT_MAX_ATTEMPTS", 5, minimum=1)
_DB_INIT_RETRY_DELAY_SECONDS = _env_float("AUTOBOT_DB_INIT_RETRY_DELAY_SECONDS", 3.0, minimum=0.0)

# Kept under its historical name: callers and tests reference it here.
_is_permanent_db_error = shared_db.is_permanent_db_error


def _sql_echo_enabled() -> bool:
    """Whether SQLAlchemy should echo every statement to the logger (#15587).

    Wires ``logging.log_sql`` -- previously read only by
    ``services/config_service.py`` for the settings UI and consulted nowhere
    else, so toggling it in the UI persisted a value and changed nothing.

    Must use ``get_nested`` rather than ``ConfigManager.get()``: the latter
    is a flat top-level-dict lookup and never matches a dotted key like
    "logging.log_sql" (same trap documented in
    ``autobot_shared/logging_manager.py``'s log-level read).
    """
    return bool(config_manager.get_nested("logging.log_sql", False))


def _build_engine() -> AsyncEngine:
    """Create the pooled engine for the deployment's PostgreSQL (pool sizes from SSOT, #2860)."""
    config = get_deployment_config()

    if not config.postgres_enabled:
        raise RuntimeError(
            "PostgreSQL is not enabled for deployment mode: "
            f"{config.mode.value}. Set AUTOBOT_USER_MODE to "
            "single_company, multi_company, or provider."
        )

    engine = shared_db.create_pooled_engine(config.postgres_url, echo=_sql_echo_enabled())
    logger.info(
        "PostgreSQL async engine created: %s:%d/%s",
        config.postgres_host,
        config.postgres_port,
        config.postgres_db,
    )
    return engine


def get_async_engine() -> AsyncEngine:
    """Get the async SQLAlchemy engine singleton, created on first call."""
    return _holder.engine(_build_engine)


def get_async_session_factory() -> async_sessionmaker[AsyncSession]:
    """Get the async session factory singleton."""
    return _holder.session_maker(
        _build_engine,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
        sync_session_class=None,  # Issue #898: Disable sync session fallback
    )


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency for FastAPI endpoints to get an async database session.

    Usage:
        @router.get("/users")
        async def get_users(session: AsyncSession = Depends(get_async_session)):
            ...
    """
    async with async_session_scope(get_async_session_factory()) as session:
        yield session


@asynccontextmanager
async def db_session_context() -> AsyncGenerator[AsyncSession, None]:
    """
    Context manager for database sessions.

    Usage:
        async with db_session_context() as session:
            result = await session.execute(query)
    """
    async with async_session_scope(get_async_session_factory()) as session:
        yield session


async def _verify_postgres_connection() -> None:
    """Open one connection and run ``SELECT 1`` to confirm reachability and
    credentials. Raises the underlying driver error on failure (#12293)."""
    from sqlalchemy import text

    engine = get_async_engine()
    async with engine.begin() as conn:
        await conn.execute(text("SELECT 1"))


async def _apply_secret_unique_constraint() -> None:
    """#17850: create the secrets uniqueness constraint migration 117 skipped. Never raises."""
    from services.secret_unique_constraint import ensure_secret_unique_at_startup

    await ensure_secret_unique_at_startup()


async def _verify_and_prepare() -> None:
    """One startup attempt: confirm reachability, then apply the secrets constraint."""
    await _verify_postgres_connection()
    await _apply_secret_unique_constraint()


async def init_database() -> None:
    """
    Initialize the database connection and verify connectivity.

    Call this during application startup.

    Issue #12293: distinguishes a *permanent* credential / authorization
    misconfiguration (bad password, missing role, missing database) from
    *transient* unavailability (the database is still coming up). Permanent
    faults fail fast with a single loud CRITICAL diagnosis; transient faults get
    a bounded, clearly-logged retry (``verify_with_retry``) then give up. Both
    raise ``RuntimeError`` so startup aborts loudly.
    """
    config = get_deployment_config()
    logger.info("init_database() called - postgres_enabled=%s", config.postgres_enabled)

    if not config.postgres_enabled:
        logger.info("PostgreSQL disabled for deployment mode: %s", config.mode.value)
        return

    logger.info("PostgreSQL enabled, proceeding with initialization")
    # Password-free target string -- safe to log; never interpolate the password.
    safe_target = f"{config.postgres_user}@{config.postgres_host}:{config.postgres_port}/{config.postgres_db}"
    await shared_db.verify_with_retry(
        _verify_and_prepare,
        target=safe_target,
        role=config.postgres_user,
        max_attempts=_DB_INIT_MAX_ATTEMPTS,
        delay=_DB_INIT_RETRY_DELAY_SECONDS,
    )


@asynccontextmanager
async def isolated_session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """A session factory on a private, unpooled engine, disposed on exit (#18094).

    For one-shot work on a short-lived event loop outside the app's own loop -- e.g.
    provider-key hydration from a Celery worker init or a CLI.
    """
    async with shared_db.isolated_session_factory(get_deployment_config().postgres_url) as factory:
        yield factory


def reset_after_fork() -> None:
    """Drop the engine and session factory inherited from a parent process (#20887).

    The next ``get_async_engine()`` builds a fresh engine on the child's own loop.
    """
    if _holder.reset_after_fork():
        logger.info("Inherited PostgreSQL async engine dropped after fork")


async def close_database() -> None:
    """
    Close the database connection pool.

    Call this during application shutdown.
    """
    if await _holder.dispose():
        logger.info("PostgreSQL connection pool closed")


async def check_database_health() -> dict:
    """
    Check database health status.

    Returns:
        dict with health status information
    """
    config = get_deployment_config()

    if not config.postgres_enabled:
        return {
            "status": "disabled",
            "mode": config.mode.value,
            "message": "PostgreSQL not enabled for this deployment mode",
        }

    try:
        from sqlalchemy import text

        engine = get_async_engine()
        pool = engine.pool

        async with engine.begin() as conn:
            result = await conn.execute(text("SELECT 1"))
            result.close()

        return {
            "status": "healthy",
            "mode": config.mode.value,
            "host": config.postgres_host,
            "port": config.postgres_port,
            "database": config.postgres_db,
            "pool_size": pool.size() if pool else 0,
            "pool_checked_in": pool.checkedin() if pool else 0,
            "pool_checked_out": pool.checkedout() if pool else 0,
            "pool_overflow": pool.overflow() if pool else 0,
        }
    except Exception:
        return {
            "status": "unhealthy",
            "mode": config.mode.value,
            "error": "Database health check failed",
        }
