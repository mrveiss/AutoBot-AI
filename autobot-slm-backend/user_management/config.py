# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Dual Database Configuration for SLM User Management

Two PostgreSQL databases, both colocated on the SLM server:
1. slm_users - SLM admin users
2. autobot_users - AutoBot application users

Credentials are injected via /etc/autobot/db-credentials.env (Ansible-managed).
"""

import logging
import os

from autobot_shared import postgres_identity as pg
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.user_management.config import (  # noqa: F401  # re-exported: callers import these from here
    DatabaseConfig,
    RbacDeploymentConfig,
    get_rbac_deployment_config,
    resolve_database_config,
)

logger = get_logger(__name__)


def get_slm_db_config() -> DatabaseConfig:
    """Get SLM local database configuration.

    Reads SLM_USERS_DATABASE_URL (set by Ansible credential template).
    Falls back to component env vars for backward compatibility.
    """
    return resolve_database_config(
        os.getenv("SLM_USERS_DATABASE_URL"),
        host=os.getenv("SLM_POSTGRES_HOST", pg.SLM_DB_HOST),
        port=os.getenv("SLM_POSTGRES_PORT", str(pg.DB_PORT)),
        database=os.getenv("SLM_POSTGRES_DB", pg.SLM_USERS_DB_NAME),
        user=os.getenv("SLM_POSTGRES_USER", pg.SLM_DB_ROLE),
        password=os.getenv("SLM_POSTGRES_PASSWORD", ""),
    )


def get_autobot_db_config() -> DatabaseConfig:
    """Get AutoBot database configuration (colocated on SLM server).

    Reads AUTOBOT_USERS_DATABASE_URL (set by Ansible credential template).
    Falls back to component env vars for backward compatibility.
    """
    _warn_legacy_compose_names()
    url = os.getenv("AUTOBOT_USERS_DATABASE_URL")
    # The role is resolved only when the URL is absent: it warns about legacy
    # variable names, which are irrelevant when a full URL is supplied.
    return resolve_database_config(
        url,
        host=os.getenv("AUTOBOT_POSTGRES_HOST", pg.USERS_DB_HOST),
        port=os.getenv("AUTOBOT_POSTGRES_PORT", str(pg.DB_PORT)),
        database=os.getenv("AUTOBOT_POSTGRES_DB", pg.USERS_DB_NAME),
        user="" if url else _slm_role_on_users_db(),
        password=os.getenv("AUTOBOT_POSTGRES_PASSWORD", ""),
    )


def _slm_role_on_users_db() -> str:
    """The SLM's OWN login role on the user-management DB (#19320).

    ``AUTOBOT_POSTGRES_USER`` names the BACKEND's role (``autobot_app``); the SLM
    connects as ``slm_app`` (the Ansible postgresql role writes that into
    ``AUTOBOT_USERS_DATABASE_URL``). Reading the backend's variable here gave one
    name two meanings, so the canonical source is ``SLM_POSTGRES_USER`` and the
    old name is honoured only as a deprecated alias -- an environment that set
    it keeps connecting exactly as before.
    """
    role, legacy = os.getenv("SLM_POSTGRES_USER") or "", os.getenv("AUTOBOT_POSTGRES_USER") or ""
    if role and legacy and role != legacy:
        log_once(
            logger,
            logging.WARNING,
            "conflict",
            "SLM_POSTGRES_USER and AUTOBOT_POSTGRES_USER differ; SLM_POSTGRES_USER wins (#19320)",
        )
    if role:
        return role
    if legacy:
        log_once(
            logger,
            logging.WARNING,
            "deprecated",
            "AUTOBOT_POSTGRES_USER as the SLM's user-DB role is deprecated; set SLM_POSTGRES_USER",
        )
        return legacy
    return pg.SLM_DB_ROLE


def _warn_legacy_compose_names() -> None:
    """Name the deprecated compose variables an operator still sets (#19408).

    Compose reports them in ``AUTOBOT_COMPOSE_LEGACY_DB_VARS``. Their old names mean
    something else on a fleet host (``db-credentials.env``), so this never reads them.
    """
    names = os.getenv("AUTOBOT_COMPOSE_LEGACY_DB_VARS", "").split()
    if names:
        log_once(
            logger,
            logging.WARNING,
            "compose-legacy",
            f"Deprecated compose variables {', '.join(names)}: use AUTOBOT_POSTGRES_USER, SLM_DB_NAME and "
            "AUTOBOT_POSTGRES_DB. The old names stop working after one release (#19948)",
        )
