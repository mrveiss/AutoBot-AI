# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Operator entry point: move legacy SSO secrets into the SLM vault, by human approval (#10153, #22630).

The same single approved path as ``migrate_system_secrets_to_vault.py`` (one approval, N named keys),
limited to the ``sso:provider:*`` keys. It no longer writes the main backend's vault and keeps the
``migrate`` / command-line shape it always had.

    python -m migrations.migrate_sso_to_unified_vault [db_url]                       # propose
    python -m migrations.migrate_sso_to_unified_vault [db_url] --approval-id <id>    # apply once approved
"""

from __future__ import annotations

import uuid
from typing import Any

from migrations.migrate_system_secrets_to_vault import main as _main
from migrations.migrate_system_secrets_to_vault import migrate as _migrate

#: Legacy SSO secret rows are named ``sso:provider:<provider id>:<field>``.
SSO_KEY_PREFIX = "sso:provider:"


def migrate(db_url: str, *, approval_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Propose (no *approval_id*) or apply the approved move of the legacy SSO secrets."""
    return _migrate(db_url, approval_id=approval_id, key_prefix=SSO_KEY_PREFIX)


if __name__ == "__main__":
    _main(key_prefix=SSO_KEY_PREFIX)
