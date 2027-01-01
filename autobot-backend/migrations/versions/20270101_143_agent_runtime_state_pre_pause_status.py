# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``agent_runtime_state.pre_pause_status``: whether the agent was switched on before it was stopped (#24484).

A pause, an error or a termination stores the status it replaces, active or disabled, and the end of the stop
restores it. ``agent_org_nodes`` has the same column for its own pause.

Chain: descends from ``20261228_142``. A single head is required, so this one is re-parented if another revision
lands first.

``NO DATA REWRITE``: one nullable column is added; no existing row is read or changed. An agent that is already
stopped has no stored value, and its resume makes it active, as before.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_column, has_table

revision: str = "20270101_143"
down_revision: Union[str, None] = "20261228_142"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Literal names: the probe ladder reads the table and column from this call (test_probe_ladder_selfcheck).
    if has_table("agent_runtime_state") and not has_column("agent_runtime_state", "pre_pause_status"):
        op.add_column("agent_runtime_state", sa.Column("pre_pause_status", sa.String(32), nullable=True))


def downgrade() -> None:
    if has_table("agent_runtime_state") and has_column("agent_runtime_state", "pre_pause_status"):
        op.drop_column("agent_runtime_state", "pre_pause_status")
