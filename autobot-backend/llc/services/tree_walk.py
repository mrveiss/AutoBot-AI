# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A parent/child tree walked by the database in one statement, not with one query per row (#18118).

Both walks are recursive CTEs with ``UNION``: a row already walked is not walked again, so a loop ends.
"""

from __future__ import annotations

import uuid

from sqlalchemy import CTE, ColumnElement, select
from sqlalchemy.orm import InstrumentedAttribute


def walk_up(
    id_column: InstrumentedAttribute, parent_column: InstrumentedAttribute, start_id: uuid.UUID | ColumnElement
) -> CTE:
    """``(id, parent_id)`` of *start_id* (an id, or a scalar subquery of one) and of every stored row above it."""
    walk = (
        select(id_column.label("id"), parent_column.label("parent_id"))
        .where(id_column == start_id)
        .cte("rows_above", recursive=True)
    )
    return walk.union(select(id_column, parent_column).where(id_column == walk.c.parent_id))


def walk_down(id_column: InstrumentedAttribute, parent_column: InstrumentedAttribute, start_id: uuid.UUID) -> CTE:
    """``(id)`` of *start_id* and of every row below it."""
    walk = select(id_column.label("id")).where(id_column == start_id).cte("rows_below", recursive=True)
    return walk.union(select(id_column).where(parent_column == walk.c.id))
