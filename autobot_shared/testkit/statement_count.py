# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Count the SQL statements one request sends to the database (#18118).

Shared by the backend and SLM tests. A list that reads one row at a time sends more statements for 10 rows
than for 1, so a test compares the two counts.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any


@contextlib.contextmanager
def count_statements(engine: Any) -> Iterator[list[str]]:
    """The statements *engine* (sync or async) executes inside the block, in order.

    An ``executemany`` is one entry. sqlalchemy is imported here, not at the top: the SLM tests stub it, and swap
    the real one in around their calls.
    """
    from sqlalchemy import event

    statements: list[str] = []

    def _record(_conn, _cursor, statement, *_rest) -> None:
        statements.append(statement)

    target = getattr(engine, "sync_engine", engine)
    event.listen(target, "after_cursor_execute", _record)
    try:
        yield statements
    finally:
        event.remove(target, "after_cursor_execute", _record)


def read_statements(statements: list[str]) -> list[str]:
    """The reads among *statements*: for a path that also writes, where the ORM may insert row by row."""
    return [s for s in statements if s.lstrip().upper().startswith(("SELECT", "WITH"))]
