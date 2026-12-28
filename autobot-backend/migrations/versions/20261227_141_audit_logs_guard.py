# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Triggers that refuse a change to a chained audit row (#22004).

The SQL and what it refuses are in ``autobot_shared/audit_chain_guard.py``, shared with the SLM's
``migrations/add_audit_logs_guard.py``. The triggers refuse nothing until the backend records the guard in
``audit_chain_anchors``, after a clean verification of the whole chain (``services/audit/db_guard.py``).

``NO DATA REWRITE``: two functions and four triggers; no stored row is read or changed. Idempotent: the
functions are replaced and a trigger that exists is left alone.

**Forward-only.** ``downgrade()`` is a no-op: see its docstring.

Chain: descends from ``20261226_140``. A single head is required, so this one is re-parented if another
revision lands first.
"""

from typing import Sequence, Union

from alembic import op

from autobot_shared.audit_chain_guard import INSTALL_STATEMENTS
from migrations.guards import has_table

revision: str = "20261227_141"
down_revision: Union[str, None] = "20261226_140"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Install the guard where both tables exist, which revision 122 ensures on PostgreSQL."""
    if op.get_bind().dialect.name != "postgresql":
        return
    if not (has_table("audit_logs") and has_table("audit_chain_anchors")):
        return
    for statement in INSTALL_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    """No-op, on purpose: rolling back must not take the protection off stored audit records (#17038).

    Code of revision 140 runs unchanged beside the triggers: it writes only chained rows and changes none.
    Code from before the hash chain (revision 122) does not: once the guard is on, its audit rows are refused.
    """
