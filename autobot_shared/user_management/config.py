# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Database connection configuration shared by both user-management services (#22559).

Pure value types and DSN assembly. This module reads no environment itself: each
service reads its own variables and passes the values in, so the variable names
and defaults stay with the service that owns them. It imports no engine code, so a
caller on a thin dependency set (the SLM migration gate) can load it without
SQLAlchemy.
"""

from __future__ import annotations

from dataclasses import dataclass

from autobot_shared.postgres_dsn import build_postgres_dsn
from autobot_shared.secret_redaction import redact_value

ASYNC_SCHEME = "postgresql+asyncpg"
_SYNC_SCHEME = "postgresql"


@dataclass(repr=False)
class DatabaseConfig:
    """Database connection configuration."""

    url: str

    def __repr__(self) -> str:
        """Mask the DSN password via the shared redactor (``RedactedReprMixin`` is pydantic-only)."""
        return f"{type(self).__name__}(url={redact_value('url', self.url)!r})"

    @property
    def sync_url(self) -> str:
        """Generate sync PostgreSQL connection URL (for Alembic)."""
        return self.url.replace(f"{ASYNC_SCHEME}://", f"{_SYNC_SCHEME}://")


def build_async_dsn(host: str, port: str | int, database: str, user: str, password: str) -> str:
    """Build an async PostgreSQL connection URL from its components."""
    return build_postgres_dsn(ASYNC_SCHEME, user, password, host, port, database)


def resolve_database_config(
    url: str | None, *, host: str, port: str | int, database: str, user: str, password: str
) -> DatabaseConfig:
    """A full URL wins verbatim; otherwise the DSN is built from the parts.

    ``url`` is the value of the service's URL variable (``None`` or empty when
    unset). The parts are the already-resolved component values.
    """
    if url:
        return DatabaseConfig(url=url)
    return DatabaseConfig(url=build_async_dsn(host, port, database, user, password))


@dataclass
class RbacDeploymentConfig:
    """Deployment configuration for RBAC middleware."""

    postgres_enabled: bool = True


def get_rbac_deployment_config() -> RbacDeploymentConfig:
    """Get deployment configuration. SLM always uses PostgreSQL."""
    return RbacDeploymentConfig(postgres_enabled=True)
