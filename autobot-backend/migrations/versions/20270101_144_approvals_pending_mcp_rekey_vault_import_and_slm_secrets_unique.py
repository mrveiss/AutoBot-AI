# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING proposal each: MCP token re-key, credential vault import, the SLM secret actions (#17038).

The propose routes read for an open proposal and then create one, so two requests can both create. A partial unique
index makes the second insert fail, and the route then answers with the winner:

- ``mcp_tokens_rekey`` (#22818) and ``connector_vault_import`` (#22646) cover everything they are about and carry a
  ``scope`` marker with one value, so one proposal may be pending per action;
- ``slm_secret_vault_migrate`` and ``slm_secret_remote_copy_remove`` (#22655) carry the digest of their key names in
  ``node_id``, so one may be pending per action and key set, and another key set still gets its own;
- ``slm_sso_config_reseal`` (#22655) names the root key it re-seals under in ``node_id``: one per root key.

Chain: descends from ``20270101_143``. A single head is required, so this one is re-parented if another revision
lands first.

``NO DATA REWRITE``: rows that are already duplicated are left exactly as they are, and nothing is deleted. An index
with surplus rows only covers rows created after the newest of them, so the upgrade cannot fail on them
(``migrations.pending_unique``).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_index, has_table
from migrations.pending_unique import create_over_duplicates

revision: str = "20270101_144"
down_revision: Union[str, None] = "20270101_143"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "approvals"
#: ``(index, action, key expressions)``.
_INDEXES = (
    ("uq_approvals_pending_mcp_tokens_rekey", "mcp_tokens_rekey", ("(context ->> 'scope')",)),
    ("uq_approvals_pending_connector_vault_import", "connector_vault_import", ("(context ->> 'scope')",)),
    (
        "uq_approvals_pending_slm_secret_vault_migrate",  # pragma: allowlist secret
        "slm_secret_vault_migrate",  # pragma: allowlist secret
        ("(context ->> 'node_id')",),
    ),
    (
        "uq_approvals_pending_slm_secret_remote_copy_remove",  # pragma: allowlist secret
        "slm_secret_remote_copy_remove",  # pragma: allowlist secret
        ("(context ->> 'node_id')",),
    ),
    ("uq_approvals_pending_slm_sso_config_reseal", "slm_sso_config_reseal", ("(context ->> 'node_id')",)),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not has_table(_TABLE):
        return
    # No insert may land between counting the duplicates and building the index; reads are not blocked.
    bind.execute(sa.text(f"LOCK TABLE {_TABLE} IN SHARE MODE"))
    for index, action, keys in _INDEXES:
        if not has_index(_TABLE, index):
            create_over_duplicates(bind, index, action, keys)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for index, _action, _keys in _INDEXES:
        if has_index(_TABLE, index):
            op.drop_index(index, table_name=_TABLE)
