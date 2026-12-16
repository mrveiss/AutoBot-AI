# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Add ``llc_workspace_leases.generation``: the fencing token of a workspace grant (#23221).

Revision ID: 20261215_132
Revises: 20261213_131

Every new grant row on a path takes the path's previous highest generation plus one. A writer carries the
generation it was granted, and the confirm-and-renew at command start refuses a stale one (``WorkspaceFenced``), so
a holder of an earlier grant (its lease expired and was granted again while it stalled) can no longer start work in
the workspace the newer grant now covers. ``generation > 0`` marks a granted-with-token row; ``0`` is a row that
predates the column.

``NO DATA LOSS``: additive only: a ``BIGINT NOT NULL DEFAULT 0`` column, so existing rows are filled with ``0`` and
nothing is rewritten, plus a partial unique index on ``(path, generation) WHERE generation > 0`` that existing rows
(all ``0``) fall outside, so it cannot fail on existing data. Idempotent (``has_column`` / ``has_index``).
``downgrade`` drops the index and the column when present, like 131.

Chain: descends from ``20261213_131``. A single head is required, so this one is re-parented whenever the
revisions before it change.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_column, has_index, has_table

revision: str = "20261215_132"
down_revision: Union[str, None] = "20261213_131"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "llc_workspace_leases"
_INDEX = "uq_llc_workspace_leases_path_generation"


def upgrade() -> None:
    if not has_table(_TABLE):
        return
    if not has_column(_TABLE, "generation"):
        # the literal table name: the probe ladder (migrations/baseline.py) reads add_column's first argument
        op.add_column(
            "llc_workspace_leases",
            sa.Column("generation", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        )
    if not has_index(_TABLE, _INDEX):
        op.create_index(_INDEX, _TABLE, ["path", "generation"], unique=True, postgresql_where=sa.text("generation > 0"))


def downgrade() -> None:
    if not has_table(_TABLE):
        return
    if has_index(_TABLE, _INDEX):
        op.drop_index(_INDEX, table_name=_TABLE)
    if has_column(_TABLE, "generation"):
        op.drop_column(_TABLE, "generation")
