# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Heartbeat tables: the status before a stop (#24484), and times with a time zone (#24504).

``agent_runtime_state.pre_pause_status``: whether the agent was switched on before it was stopped. A pause, an error
or a termination stores the status it replaces, active or disabled, and the end of the stop restores it.
``agent_org_nodes`` has the same column for its own pause. It is nullable: an agent that is already stopped has no
stored value, and its resume makes it active, as before.

Chain: descends from ``20261228_142``. A single head is required, so this one is re-parented if another revision
lands first.

Revisions 007, 043b and 046 made the times of these tables without a time zone, and the driver refuses the
``now_utc()`` the code writes to such a column. Each is converted only while it has no time zone, so a table built
from the models is left alone. Its instant is kept: the code wrote UTC; ``created_at`` and ``updated_at`` were set by
the database's own ``now()``, which a column without a time zone stores in the time zone of the session.

The downgrade takes the time zone from every one of these columns, also from one that had it before this revision.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_column, has_table

revision: str = "20270101_143"
down_revision: Union[str, None] = "20261228_142"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_UTC = "'UTC'"
_SESSION_ZONE = "current_setting('TimeZone')"

#: (table, column, the zone its values without a time zone are in)
_TIMES = (
    ("agent_runtime_state", "last_heartbeat_at", _UTC),
    ("agent_runtime_state", "paused_at", _UTC),
    ("agent_runtime_state", "error_at", _UTC),
    ("agent_runtime_state", "created_at", _SESSION_ZONE),
    ("agent_runtime_state", "updated_at", _SESSION_ZONE),
    ("heartbeat_runs", "started_at", _UTC),
    ("heartbeat_runs", "finished_at", _UTC),
    ("heartbeat_runs", "created_at", _SESSION_ZONE),
    ("heartbeat_runs", "updated_at", _SESSION_ZONE),
    ("agent_wakeup_requests", "consumed_at", _UTC),
    ("agent_wakeup_requests", "created_at", _SESSION_ZONE),
    ("agent_wakeup_requests", "updated_at", _SESSION_ZONE),
)


def _set_time_zone(with_zone: bool) -> None:
    """Convert each column of ``_TIMES`` that is not of that type yet. PostgreSQL only: SQLite has one time type."""
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for table, column, zone in _TIMES:
        if not has_table(table):
            continue
        types = {c["name"]: c["type"] for c in sa.inspect(bind).get_columns(table)}
        if column in types and types[column].timezone != with_zone:
            op.alter_column(
                table,
                column,
                type_=sa.DateTime(timezone=with_zone),
                postgresql_using=f"{column} AT TIME ZONE {zone}",
            )


def upgrade() -> None:
    # Literal names: the probe ladder reads the table and column from this call (test_probe_ladder_selfcheck).
    if has_table("agent_runtime_state") and not has_column("agent_runtime_state", "pre_pause_status"):
        op.add_column("agent_runtime_state", sa.Column("pre_pause_status", sa.String(32), nullable=True))
    _set_time_zone(True)


def downgrade() -> None:
    _set_time_zone(False)
    if has_table("agent_runtime_state") and has_column("agent_runtime_state", "pre_pause_status"):
        op.drop_column("agent_runtime_state", "pre_pause_status")
