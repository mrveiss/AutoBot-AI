# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Dual Database Engine Management for SLM

Two SQLAlchemy async engines:
- slm_engine: Local SLM admin users
- autobot_engine: Remote AutoBot application users

Pool sizes are coordinated via SSOT config (#2860).
"""

import asyncio
import logging
import socket
import ssl
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import HTTPException, status
from sqlalchemy import MetaData
from sqlalchemy.exc import DataError, IntegrityError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from autobot_shared.db_session import async_session_scope
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.redaction import safe_log_text
from autobot_shared.user_management.database import (
    LazyEngine,
    UsersDatabaseHealth,
    create_pooled_engine,
    users_database_health,
    verify_engine,
)
from user_management.config import get_autobot_db_config, get_slm_db_config

logger = get_logger(__name__)

# The connection or the server's operation failed: not a request's fault, and not a fault of our code.
_DATABASE_NOT_USABLE = (
    OperationalError,
    InterfaceError,
    PoolTimeoutError,
    ConnectionError,
    TimeoutError,
    socket.gaierror,
    ssl.SSLError,
)
# State classes: connection (08), login (28), no such database (3D), resources (53), operator (57); 42501 is no right.
_NOT_USABLE_STATES = ("08", "28", "3D", "42501", "53", "57")
# State class "data exception": asyncpg's refused values arrive as a plain DBAPIError, not as a DataError.
_REFUSED_VALUE_STATE = "22"
_AUTOBOT_USERS_NOT_USABLE = "AutoBot's user database refused the SLM or did not answer. The SLM's log names the cause."

# Engine + session maker per database, each behind its own lazy double-checked
# holder (#2854, shared in #22559).
_slm = LazyEngine()
_autobot = LazyEngine()


def _sqlstate(exc: Exception) -> str:
    """The server's state code for *exc*, wrapped by SQLAlchemy or not; empty when it carries none."""
    state = getattr(getattr(exc, "orig", exc), "sqlstate", None)
    return state if isinstance(state, str) else ""


def _database_not_usable(exc: Exception) -> bool:
    """Whether the database cannot serve any request: closed, out of reach, or refusing the login or its rights.

    A failed connect raises the driver's own error, known by its ``sqlstate``; SQLAlchemy wraps the later ones.
    A connect to several addresses that all fail raises a plain ``OSError``.
    """
    if isinstance(exc, _DATABASE_NOT_USABLE) or type(exc) is OSError:
        return True
    return _sqlstate(exc).startswith(_NOT_USABLE_STATES)


def _value_refused(exc: Exception) -> bool:
    """Whether the database answered, and refused a value of the request."""
    return isinstance(exc, (IntegrityError, DataError)) or _sqlstate(exc).startswith(_REFUSED_VALUE_STATE)


def reraise_database_fault(exc: Exception) -> None:
    """For a route's catch-all: raise *exc* again unless it is the request's fault.

    An unusable database then reaches ``get_autobot_db`` (503), and any other database error is a 500.
    A value the database refuses (integrity, data) is the request's fault and stays with the route.
    """
    if _database_not_usable(exc) or (isinstance(exc, SQLAlchemyError) and not _value_refused(exc)):
        raise exc


def _build_slm_engine() -> AsyncEngine:
    """Create the SLM (local) database engine."""
    engine = create_pooled_engine(get_slm_db_config().url)
    logger.info("Created SLM database engine")
    return engine


def _build_autobot_engine() -> AsyncEngine:
    """Create the AutoBot (users) database engine."""
    engine = create_pooled_engine(get_autobot_db_config().url)
    logger.info("Created AutoBot database engine")
    return engine


def get_slm_engine() -> AsyncEngine:
    """Get or create SLM database engine (local)."""
    return _slm.engine(_build_slm_engine)


def get_autobot_engine() -> AsyncEngine:
    """Get or create AutoBot database engine (remote on Redis VM)."""
    return _autobot.engine(_build_autobot_engine)


def get_slm_session_maker() -> async_sessionmaker[AsyncSession]:
    """The SLM database's session factory, built on first use and shared by the process."""
    return _slm.session_maker(_build_slm_engine)


def get_autobot_session_maker() -> async_sessionmaker[AsyncSession]:
    """The main AutoBot database's session factory, read by the SLM; built on first use."""
    return _autobot.session_maker(_build_autobot_engine)


@asynccontextmanager
async def get_slm_session() -> AsyncGenerator[AsyncSession, None]:
    """Get SLM database session (context manager)."""
    async with async_session_scope(get_slm_session_maker()) as session:
        yield session


async def get_slm_db() -> AsyncGenerator[AsyncSession, None]:
    """The FastAPI dependency for an SLM database session (#12771).

    One definition, injected with ``Depends(get_slm_db)``. Six byte-identical
    copies of this used to live in the routers that needed it, which meant six
    distinct function objects: a test overriding one via
    ``app.dependency_overrides`` silently left the other five live. Overriding
    this one now covers every router that depends on it.
    """
    async with get_slm_session() as session:
        yield session


@asynccontextmanager
async def get_autobot_session() -> AsyncGenerator[AsyncSession, None]:
    """Get AutoBot database session (context manager)."""
    async with async_session_scope(get_autobot_session_maker()) as session:
        yield session


async def get_autobot_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an AutoBot database session; a database that cannot serve it is a 503."""
    try:
        async with get_autobot_session() as session:
            yield session
    except Exception as exc:
        if not _database_not_usable(exc):
            raise
        cause = getattr(exc, "orig", None) or exc
        logger.error("AutoBot's users database could not serve a request: %s", safe_log_text(cause))
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=_AUTOBOT_USERS_NOT_USABLE) from exc


async def prepare_slm_users_database(metadata: MetaData) -> None:
    """Startup: wait until the SLM users database answers, then create its missing tables (#23429).

    A database that is still coming up is retried; a refused password or a missing database raises at once.
    """
    engine = get_slm_engine()
    await verify_engine(engine)
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)


async def verify_autobot_users_database() -> None:
    """Startup: the same check for AutoBot's users database, in the background and never fatal (#23429).

    The SLM manages a fleet before AutoBot is installed, and while AutoBot is down, so it only reports the fault.
    """
    try:
        await verify_engine(get_autobot_engine(), level=logging.WARNING)
    except Exception as exc:
        logger.warning(
            "AutoBot's users database is not usable (%s): the SLM runs, but its pages for AutoBot users and teams "
            "do not work until the database answers",
            type(exc).__name__,
        )


async def health_check_slm() -> UsersDatabaseHealth:
    """The SLM users database, which holds the SLM's own logins."""
    return await users_database_health(get_slm_engine, "SLM users")


async def health_check_autobot() -> UsersDatabaseHealth:
    """AutoBot's users database, which the SLM's pages for AutoBot users and teams read."""
    return await users_database_health(get_autobot_engine, "AutoBot users")


async def users_databases_health() -> dict[str, UsersDatabaseHealth]:
    """Both checks at once, keyed by database."""
    slm, autobot = await asyncio.gather(health_check_slm(), health_check_autobot())
    return {"slm_users": slm, "autobot_users": autobot}


async def close_engines() -> None:
    """Close all database engines and drop their session makers (for graceful shutdown)."""
    if await _slm.dispose():
        logger.info("Closed SLM database engine")
    if await _autobot.dispose():
        logger.info("Closed AutoBot database engine")


# Alias for rbac_middleware compatibility (uses SLM database by default)
db_session_context = get_slm_session
