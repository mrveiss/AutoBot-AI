# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Record the content checksum of a plugin's files when an admin enables it (#21926).

Revision ID: 20261130_128
Revises: 20261124_125
Create Date: 2026-11-30 00:00:00.000000

``NO DATA LOSS``: one new nullable column. Existing rows keep ``NULL`` (no checksum was ever recorded
for them); nothing is backfilled here, because a checksum computed now would bless whatever is on disk now.
A row without a checksum is "unrecorded", never "verified": an admin's next enable records one.
Downgrade drops only that column, and with it the recorded checksums.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_column

revision: str = "20261130_128"
down_revision: Union[str, None] = "20261124_125"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if has_column("plugin_enable_state", "content_sha256"):
        return
    op.add_column("plugin_enable_state", sa.Column("content_sha256", sa.String(64), nullable=True))


def downgrade() -> None:
    if has_column("plugin_enable_state", "content_sha256"):
        op.drop_column("plugin_enable_state", "content_sha256")
