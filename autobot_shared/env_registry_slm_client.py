# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Backend-to-SLM client AUTOBOT_* registrations (#22030) and the SLM's backend-copy delete retry (#23200).

Sibling module imported by ``env_registry.py``'s grouped block.
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLM_REQUEST_TIMEOUT",
        type=float,
        default=15.0,
        description=(
            "Seconds one backend request to the SLM's role-owner and node-service API may take in total "
            "(autobot-backend/services/slm_node_services.py, #22030)."
        ),
        component="backend",
        range=(1.0, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REDIS_NODE_CACHE_TTL",
        type=int,
        default=60,
        description=(
            "Seconds the backend's Redis service manager reuses the Redis node it resolved from the SLM's `redis` "
            "role owner before asking again (autobot-backend/services/redis_service_errors.py, #22030)."
        ),
        component="backend",
        range=(0, 3600),
    )
)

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

register_env_var(
    EnvVarSpec(
        name="SLM_PENDING_COPY_DELETE_SAVE_BUDGET_SECONDS",
        type=int,
        default=5,
        description=(
            "Most seconds an LLM-settings save waits for its post-commit main-backend key-copy delete pass; "
            "copies not reached in time are retried by the worker (#23200)."
        ),
        component="slm",
        range=(1, 60),
    )
)
