# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concepts whose system of record is Redis or process memory (#15663).

Declare a new one here, with a ``note`` saying why it may be lost; ``store_authority`` states the
rules and composes the table.
"""

from __future__ import annotations

from autobot_shared.store_authority_types import Concept, Store

VOLATILE_CONCEPTS: dict[str, Concept] = {
    "plugin_capability_approval": Concept(
        name="plugin_capability_approval",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/plugin_approvals.py",),
        rebuilt_by="Nothing rebuilds it: an administrator approves the package again. CapabilityChecker holds a "
        "per-process copy, read again from the store within AUTOBOT_PLUGIN_GRANT_TTL_S.",
        note="Deliberate exception (#17459). What an administrator approved for a package that is not shipped, kept "
        "without expiry until an unload or a reinstall. Losing it is the safe side: the package is granted "
        "nothing until it is approved again, and each approval is in the durable audit trail.",
    ),
}
