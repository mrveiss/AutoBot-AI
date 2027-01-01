# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM Database Service

Database connection and session management.
Uses PostgreSQL for all database operations (Issue #786).
"""

import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from autobot_shared.audit_chain_writer import require_chain_key
from autobot_shared.env_utils import env_registered
from autobot_shared.ssot_config import config as config_ssot
from autobot_shared.user_management.database import verify_engine
from config import settings
from models.auth_revocation import PasswordEpoch, RevokedToken
from models.backend_copy_tombstone import BackendCopyTombstone
from models.database import Base, Setting
from models.pending_backend_copy_delete import PendingBackendCopyDelete
from models.post_sync_action_run import PostSyncActionRun
from models.slm_vault_secret import SlmVaultSecret

# Tables whose models live outside models/database.py (its file-size ceiling). Imported
# here so they are on Base.metadata before create_all runs (#17455).
_EXTRA_MODELS = (  # revocation #18663; vault #22630; pending backend copy deletes #23200
    PostSyncActionRun,
    RevokedToken,
    PasswordEpoch,
    SlmVaultSecret,
    PendingBackendCopyDelete,
    BackendCopyTombstone,  # #23199
)

# #10491/#23391: the one registered driver bound the shared engine uses (AUTOBOT_DB_DRIVER_TIMEOUT_SECONDS).
_DRIVER_TIMEOUT_SECONDS = env_registered("AUTOBOT_DB_DRIVER_TIMEOUT_SECONDS", positive_finite=True)

# SSOT-derived seed defaults — env vars match PortConfig/VMConfig aliases
_BACKEND_HOST = config_ssot.vm.main
_PROMETHEUS_PORT = os.getenv("AUTOBOT_PROMETHEUS_PORT", "9090")
_GRAFANA_PORT = os.getenv("AUTOBOT_GRAFANA_PORT", "3000")
_SSOT_PROMETHEUS_URL = f"http://{_BACKEND_HOST}:{_PROMETHEUS_PORT}"
_SSOT_GRAFANA_URL = f"http://{_BACKEND_HOST}:{_GRAFANA_PORT}"

logger = logging.getLogger(__name__)


class DatabaseService:
    """Manages database connections and sessions."""

    def __init__(self):
        self.engine = None
        self.session_factory = None
        self._initialized = False

    def describe_failure(self, exc: BaseException) -> str:
        """Where the connection was attempted and how it failed, never credentials (#18665)."""
        from services.db_transaction_errors import describe_connect_failure

        return describe_connect_failure(exc, settings.database_url)

    async def initialize(self) -> None:
        """Initialize the database connection and create tables (#786)."""
        if self._initialized:
            return

        # Fail closed (#17219): without the audit-chain MAC key no audit_logs row can be written.
        require_chain_key()
        database_url = settings.database_url
        logger.info("Connecting to PostgreSQL database")

        self.engine = create_async_engine(
            database_url,
            echo=settings.debug,
            future=True,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_pool_max_overflow,
            pool_recycle=settings.db_pool_recycle,
            pool_pre_ping=True,  # Verify connections before use
            # #10491: command_timeout bounds the pre_ping SELECT 1 so a silently
            # dropped (WSL idle) connection fails fast instead of hanging ~30s on
            # the dead socket. timeout only covers new connects, not queries.
            connect_args={"timeout": _DRIVER_TIMEOUT_SECONDS, "command_timeout": _DRIVER_TIMEOUT_SECONDS},
        )

        self.session_factory = async_sessionmaker(
            self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        # #18663: the shared password-epoch rule reads and writes this database from the
        # moment it has a session -- installed BEFORE anything below can fail, so a
        # half-initialized SLM never falls back to a Redis it does not own.
        from services.password_epoch_store import install as install_epoch_store

        install_epoch_store()

        await verify_engine(self.engine)  # #23429: a database still coming up is retried, a refused password is not
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        await self._initialize_defaults()
        self._initialized = True
        logger.info("Database initialized successfully")

    @staticmethod
    def _ui_preference_defaults() -> dict:
        """UI/display preference defaults (#1306)."""
        return {
            "system_name": (
                "AutoBot Production",
                "string",
                "Display name for this installation",
            ),
            "default_timezone": (
                "UTC",
                "string",
                "Default timezone for displaying dates and times",
            ),
            "dark_mode": ("true", "bool", "Use dark theme for the interface"),
            "auto_refresh": (
                "true",
                "bool",
                "Automatically refresh data on dashboards",
            ),
            "refresh_interval": (
                "30",
                "int",
                "Dashboard auto-refresh interval in seconds",
            ),
        }

    def _build_required_settings(self) -> dict:
        """Helper for _initialize_defaults. Ref: #1088."""
        return {
            "initialized": ("true", "bool", "Database initialization flag"),
            "monitoring_location": (
                "local",
                "string",
                "Monitoring services location (local/external)",
            ),
            "prometheus_url": (
                _SSOT_PROMETHEUS_URL,
                "string",
                "Prometheus server URL",
            ),
            "grafana_url": (
                _SSOT_GRAFANA_URL,
                "string",
                "Grafana server URL",
            ),
            "heartbeat_timeout": (
                "60",
                "int",
                "Node heartbeat timeout in seconds",
            ),
            "auto_reconcile": (
                "false",
                "bool",
                "Enable automatic role reconciliation",
            ),
            "auto_remediate": (
                "true",
                "bool",
                "Enable auto-restart of SLM agent on degraded nodes",
            ),
            "auto_restart_services": (
                "true",
                "bool",
                "Enable auto-restart of failed AutoBot services",
            ),
            "auto_rollback": (
                "false",
                "bool",
                "Enable automatic deployment rollback on failure",
            ),
            "rollback_window_seconds": (
                "600",
                "int",
                "Time window (seconds) for auto-rollback eligibility",
            ),
            **self._ui_preference_defaults(),
        }

    async def _initialize_defaults(self) -> None:
        """Initialize default settings and ensure all required settings exist."""
        async with self.session_factory() as session:
            from sqlalchemy import select

            required_settings = self._build_required_settings()

            # Check which settings exist
            result = await session.execute(select(Setting))
            existing_keys = {s.key for s in result.scalars().all()}

            # Add missing settings
            added = []
            for key, (value, value_type, description) in required_settings.items():
                if key not in existing_keys:
                    session.add(
                        Setting(
                            key=key,
                            value=value,
                            value_type=value_type,
                            description=description,
                        )
                    )
                    added.append(key)

            if added:
                await session.commit()
                logger.info("Added missing settings: %s", ", ".join(added))

    async def close(self) -> None:
        """Close the database connection."""
        if self.engine:
            await self.engine.dispose()
            self._initialized = False
            logger.info("Database connection closed")

    async def health_check(self) -> dict:
        """Check database connectivity and return health status (#786)."""
        if not self._initialized:
            return {"status": "unhealthy", "error": "Database not initialized"}

        try:
            async with self.session_factory() as session:
                from sqlalchemy import text

                result = await session.execute(text("SELECT 1"))
                result.scalar()
            return {"status": "healthy", "database": "postgresql"}
        except Exception as e:
            logger.error("Database health check failed: %s", e)
            return {"status": "unhealthy", "error": "Health check failed"}

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[AsyncSession, None]:
        """Get a database session."""
        if not self._initialized:
            await self.initialize()

        async with self.session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception as exc:
                # A route's 4xx refusal passes through here: it is an answer, not a database error.
                if not (isinstance(exc, HTTPException) and exc.status_code < 500):
                    logger.exception("Database session error, rolling back")
                await session.rollback()
                raise


db_service = DatabaseService()


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency for database sessions."""
    async with db_service.session() as session:
        yield session
