# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the shared user-management database config helpers (#22559)."""

from autobot_shared.user_management.config import (
    DatabaseConfig,
    RbacDeploymentConfig,
    build_async_dsn,
    get_rbac_deployment_config,
    resolve_database_config,
)

_PARTS = {
    "host": "parts-host",
    "port": "6543",
    "database": "parts_db",
    "user": "partsuser",
    "password": "partspw",  # pragma: allowlist secret
}
_URL = "postgresql+asyncpg://urluser:urlpw@url-host:6000/url_db"  # pragma: allowlist secret


def test_build_async_dsn_assembles_the_asyncpg_url():
    expected = "postgresql+asyncpg://u:pw@h:5432/db"  # pragma: allowlist secret
    assert build_async_dsn("h", 5432, "db", "u", "pw") == expected  # pragma: allowlist secret


def test_build_async_dsn_without_a_password_has_no_colon():
    assert build_async_dsn("h", "5432", "db", "u", "") == "postgresql+asyncpg://u@h:5432/db"


def test_build_async_dsn_escapes_reserved_characters_in_credentials():
    url = build_async_dsn("h", 5432, "db", "u@x", "p:w/d")  # pragma: allowlist secret
    assert url == "postgresql+asyncpg://u%40x:p%3Aw%2Fd@h:5432/db"  # pragma: allowlist secret


def test_url_is_used_verbatim_and_beats_the_parts():
    assert resolve_database_config(_URL, **_PARTS).url == _URL


def test_parts_build_the_dsn_when_no_url_is_given():
    expected = "postgresql+asyncpg://partsuser:partspw@parts-host:6543/parts_db"  # pragma: allowlist secret
    assert resolve_database_config(None, **_PARTS).url == expected


def test_an_empty_url_counts_as_unset():
    """Contrast with the verbatim case: a blank URL variable must fall through to the parts."""
    assert resolve_database_config("", **_PARTS).url.startswith("postgresql+asyncpg://partsuser:")


def test_sync_url_swaps_only_the_driver_scheme():
    expected = "postgresql://urluser:urlpw@url-host:6000/url_db"  # pragma: allowlist secret
    assert DatabaseConfig(url=_URL).sync_url == expected


def test_repr_does_not_expose_the_password():
    rendered = repr(DatabaseConfig(url="postgresql+asyncpg://u:s3cr3t-pw@h:5432/db"))
    assert "s3cr3t-pw" not in rendered
    assert "h:5432/db" in rendered


def test_rbac_deployment_config_always_enables_postgres():
    assert get_rbac_deployment_config() == RbacDeploymentConfig(postgres_enabled=True)
