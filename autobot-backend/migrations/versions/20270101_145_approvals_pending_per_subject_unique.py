# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING proposal per subject for the kinds that had no index (#23552, #23059, #17038).

Each proposer reads for an open proposal and then creates one, so two requests can both create. A partial unique
index makes the second insert fail, which the proposer answers as "already proposed".

Chain: descends from ``20270101_144``. A single head is required, so this one is re-parented if another revision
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

revision: str = "20270101_145"
down_revision: Union[str, None] = "20270101_144"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "approvals"
#: ``(index, context field that names the kind, its value, key expressions)``.
_INDEXES = (
    (
        "uq_approvals_pending_provider_key_env_migration",  # pragma: allowlist secret
        "action",
        "provider_key_env_migration",  # pragma: allowlist secret
        ("(context ->> 'scope')",),
    ),
    (
        "uq_approvals_pending_legacy_transcript_delete",
        "action",
        "legacy_transcript_delete",
        ("(context ->> 'session_id')",),
    ),
    (
        "uq_approvals_pending_collection_space_stamp",
        "action",
        "stamp_collection_embedding_space",
        ("(context ->> 'collection')",),
    ),
    ("uq_approvals_pending_project_backfill", "action", "llc.project_backfill", ("(context ->> 'company_id')",)),
    (
        "uq_approvals_pending_ai_line_change",
        "action",
        "ai_line.set_line",
        (
            "(context ->> 'scope_id')",
            "(context ->> 'action_key')",
            "(context ->> 'line')",
            "(coalesce(context ->> 'plan_ref', requested_by_agent))",
        ),
    ),
    (
        "uq_approvals_pending_code_source_removal_retry",
        "action",
        "llc.code_source_removal_retry",
        ("(coalesce(company_id::text, ''))",),
    ),
    (
        "uq_approvals_pending_attachment_orphan_files",
        "kind",
        "attachment_orphan_files",
        ("(context ->> 'kind')", "requested_by_agent"),
    ),
    (
        "uq_approvals_pending_code_index_legacy_removal",
        "action",
        "code_index_legacy_removal",
        ("(context ->> 'collection')",),
    ),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not has_table(_TABLE):
        return
    # No insert may land between counting the duplicates and building the index; reads are not blocked.
    bind.execute(sa.text(f"LOCK TABLE {_TABLE} IN SHARE MODE"))
    for index, field, value, keys in _INDEXES:
        if not has_index(_TABLE, index):
            create_over_duplicates(bind, index, value, keys, field)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for index, *_rest in _INDEXES:
        if has_index(_TABLE, index):
            op.drop_index(index, table_name=_TABLE)
