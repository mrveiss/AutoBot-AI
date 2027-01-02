# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The MySQL driver, which is not a declared dependency (#24407).

Whether to add it is the owner's decision. Until then a MySQL database is answered with a plain statement
instead of a bare "no module named".
"""

from __future__ import annotations

from types import ModuleType

MYSQL_UNAVAILABLE = "MySQL databases are not available on this installation: its driver (aiomysql) is not installed"


class MysqlUnavailableError(RuntimeError):
    """A MySQL database was asked for and there is no driver to reach it."""


def load_mysql_driver() -> ModuleType:
    """The ``aiomysql`` module, or :class:`MysqlUnavailableError`."""
    try:
        import aiomysql
    except ImportError as exc:
        raise MysqlUnavailableError(MYSQL_UNAVAILABLE) from exc
    return aiomysql


def failure_text(exc: BaseException, general: str) -> str:
    """What the user is told about *exc*: that there is no driver, or *general* for everything else."""
    return MYSQL_UNAVAILABLE if isinstance(exc, MysqlUnavailableError) else general
