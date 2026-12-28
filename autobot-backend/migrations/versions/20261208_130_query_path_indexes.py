# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Indexes the deleted ``database/migrations/`` chain declared, where a real query uses them (#22850).

That chain was never applied (deleted in #22849), so the indexes it declared exist on no migrated database.
Each was checked against the queries that read its table on main; only the shapes a query actually uses
are created, as composite indexes matching that query:

- ``ix_secrets_owner_scope`` (owner_id, scope): ``Secret.owner_id == user_id AND Secret.scope == 'user'``
  in ``api/user_provider_credentials.py`` (three handlers) and ``llm_shared/run_credential_loader.py``.
- ``ix_llc_work_products_work_item_created`` (work_item_id, created_at): ``work_product_service.py`` lists
  a work item's products ``WHERE work_item_id = ? ORDER BY created_at DESC LIMIT/OFFSET``.

Declared but not created, because no query would use them:

- ``ix_llc_work_products_kb_indexed`` and ``ix_llc_work_products_created_at``: the only ``kb_indexed``
  filter (``llc/kb/artifact_ingestor.py``) also filters ``work_item_id``, which the existing
  ``ix_llc_work_products_work_item_id`` (and the composite above) already narrows to one item's products;
  nothing orders or filters by ``created_at`` without ``work_item_id``.
- ``ix_secret_usage_user_secret`` (user_id, secret_id): nothing queries ``secret_usage`` by that pair; the
  one reader is ``User.secret_usage``, served by the existing ``ix_secret_usage_user_id``.

``NO DATA REWRITE``: this adds two non-unique indexes. No row or column is touched and no constraint is
added, so it cannot fail on existing data. Each create is skipped when the table is absent or the index
already exists, so a re-run is a no-op.

Chain: descends from ``20261205_129`` (main's head). A single head is required, so this one is re-parented
whenever the revisions before it change. ``migrations/baseline.py`` ``INDEX_MARKERS`` lists both indexes so
adoption bracketing runs this revision instead of stamping it.
"""

from typing import Sequence, Union

from alembic import op

from migrations.guards import has_index, has_table

revision: str = "20261208_130"
down_revision: Union[str, None] = "20261205_129"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: (table, index, columns), in creation order.
_INDEXES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("secrets", "ix_secrets_owner_scope", ("owner_id", "scope")),
    ("llc_work_products", "ix_llc_work_products_work_item_created", ("work_item_id", "created_at")),
)


def upgrade() -> None:
    for table, index, columns in _INDEXES:
        if has_table(table) and not has_index(table, index):
            op.create_index(index, table, list(columns))


def downgrade() -> None:
    for table, index, _columns in reversed(_INDEXES):
        if has_table(table) and has_index(table, index):
            op.drop_index(index, table_name=table)
