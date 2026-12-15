# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* / SLM_* environment variable registrations for the SLM's pending backend-copy deletes (#23200).

Sibling module imported by ``env_registry.py``'s grouped block (``env_registry_slm.py`` is at its line cap).
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="SLM_PENDING_COPY_DELETE_INTERVAL_SECONDS",
        type=int,
        default=60,
        description=(
            "Seconds between retries of main-backend key-copy deletes a committed LLM-settings save left "
            "pending (slm_pending_backend_copy_deletes, #23200)."
        ),
        component="slm",
        range=(5, 86400),
    )
)
