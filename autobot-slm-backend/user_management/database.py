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

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from autobot_shared.db_session import async_session_scope
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.database import LazyEngine, create_pooled_engine
from user_management.config import get_autobot_db_config, get_slm_db_config

logger = get_logger(__name__)

# Engine + session maker per database, each behind its own lazy double-checked
# holder (#2854, shared in #22559).
_slm = LazyEngine()
_autobot = LazyEngine()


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
    """The SLM database's session factory (expire_on_commit off), built on first use and shared by the process."""
    return _slm.session_maker(_build_slm_engine, expire_on_commit=False)


def get_autobot_session_maker() -> async_sessionmaker[AsyncSession]:
    """The main AutoBot database's session factory, read by the SLM; built on first use, expire_on_commit off."""
    return _autobot.session_maker(_build_autobot_engine, expire_on_commit=False)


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
    """FastAPI dependency yielding an AutoBot database session."""
    async with get_autobot_session() as session:
        yield session


async def health_check_slm() -> bool:
    """Check SLM database connection health."""
    try:
        async with get_slm_session() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception as e:
        logger.error("SLM database health check failed: %s", e)
        return False


async def health_check_autobot() -> bool:
    """Check AutoBot database connection health."""
    try:
        async with get_autobot_session() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception as e:
        logger.error("AutoBot database health check failed: %s", e)
        return False


async def close_engines() -> None:
    """Close all database engines and drop their session makers (for graceful shutdown)."""
    if await _slm.dispose():
        logger.info("Closed SLM database engine")
    if await _autobot.dispose():
        logger.info("Closed AutoBot database engine")


# Alias for rbac_middleware compatibility (uses SLM database by default)
db_session_context = get_slm_session
