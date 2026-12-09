# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Category stale-id sweep AUTOBOT_* registrations (#22223).

Sibling of ``env_registry_knowledge`` (which sits at the 600-line ceiling), imported by
``env_registry`` so registration happens on import.
"""

from __future__ import annotations

from autobot_shared.env_registry import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CATEGORY_STALE_IDS_PER_PROPOSAL",
        type=int,
        default=200,
        description=(
            "Stale category-membership ids carried by one cleanup proposal; a larger sweep is split "
            "across proposals (services/category_stale_ids_proposals.py, #22223)."
        ),
        component="knowledge",
        range=(1, 5000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CATEGORY_STALE_SWEEP_BATCH",
        type=int,
        default=500,
        description=(
            "Category-membership ids checked against the durable fact store per query during the "
            "stale-id sweep (knowledge/category_stale_ids.py, #22223)."
        ),
        component="knowledge",
        range=(1, 10000),
    )
)
