# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""seq_id decoding for the ChromaDB ``embeddings`` rebuild (#21795).

ChromaDB 0.5.x stores ``embeddings.seq_id`` as an 8-byte big-endian BLOB. SQLite does
not convert a BLOB to an integer under INTEGER affinity, so the rebuild decodes it
explicitly. A value an INTEGER column cannot hold decodes to ``None`` and is reported,
never written and never dropped.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Optional

SEQ_ID_MAX = 2**63 - 1  # largest value a SQLite INTEGER column can hold
SEQ_ID_FN = "autobot_seq_int"


def decode_seq_id(value: Any) -> Optional[int]:
    """Big-endian BLOB or integer -> int; ``None`` when no INTEGER can hold it."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        value = int.from_bytes(bytes(value), "big") if len(value) else None
    return value if isinstance(value, int) and 0 <= value <= SEQ_ID_MAX else None


def register_decoder(conn: sqlite3.Connection) -> None:
    """Expose ``decode_seq_id`` to SQL as ``SEQ_ID_FN`` on ``conn``."""
    conn.create_function(SEQ_ID_FN, 1, decode_seq_id, deterministic=True)


def count_undecodable(conn: sqlite3.Connection) -> int:
    """Rows of ``embeddings`` whose seq_id has no INTEGER form (decoder must be registered)."""
    # nosemgrep: autobot-sql-string-format
    sql = f"SELECT COUNT(*) FROM embeddings WHERE {SEQ_ID_FN}(seq_id) IS NULL"  # nosec B608
    return conn.execute(sql).fetchone()[0]


def select_expr(col: str) -> str:
    """SELECT expression for ``col``: seq_id goes through the decoder, others pass through."""
    return f'{SEQ_ID_FN}("{col}")' if col == "seq_id" else f'"{col}"'
