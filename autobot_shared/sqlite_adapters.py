# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Explicit sqlite3 adapters for ``datetime`` values (#22933).

Python 3.12 deprecated the interpreter's *implicit* ``datetime`` adapter. The
adapters here reproduce its exact output (``isoformat(" ")``), so rows already on
disk keep the same text, but the choice is now ours and not a deprecated default.

Registration is process-global in ``sqlite3``; every module that opens a sqlite
database and binds datetimes calls :func:`register_datetime_adapters` once at import.
"""

import sqlite3
from datetime import date, datetime

_REGISTERED = False


def adapt_datetime(value: datetime) -> str:
    """Text stored for a ``datetime`` (the same form the implicit adapter wrote)."""
    return value.isoformat(" ")


def adapt_date(value: date) -> str:
    """Text stored for a ``date``."""
    return value.isoformat()


def register_datetime_adapters() -> None:
    """Register the explicit ``date`` / ``datetime`` adapters; safe to call repeatedly."""
    global _REGISTERED
    if _REGISTERED:
        return
    sqlite3.register_adapter(datetime, adapt_datetime)
    sqlite3.register_adapter(date, adapt_date)
    _REGISTERED = True
