# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""LLC outbox AUTOBOT_* environment variable registrations (#22642).

Sibling module chained from ``env_registry_llc`` because
``env_registry.py`` is closed to new entries. Registration contract (import
side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS",
        type=int,
        default=10,
        description=(
            "Failed removals a disposed project's code-source outbox entry may accumulate before it is "
            "marked stuck and proposed for human review (#22642). Floored at 1."
        ),
        range=(1, None),
        component="orchestrator",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLC_CODE_SOURCE_REMOVAL_RETRY_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds a code-source removal outbox entry waits after a failed attempt before it is "
            "retried (#22642). Floored at 30 seconds."
        ),
        range=(30, None),
        component="orchestrator",
    )
)
