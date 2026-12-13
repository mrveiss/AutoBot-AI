# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Restart timing AUTOBOT_* environment variable registrations (#22946).

Sibling module chained from ``env_registry_backend_services``, because ``env_registry.py`` is closed to new
entries. Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RESTART_FLUSH_DELAY_SECONDS",
        type=float,
        default=1.0,
        description=(
            "Seconds a deferred restart waits for the HTTP response that scheduled it to flush before it "
            "starts killing the services that carried it: the SLM's service restarts and the backend's "
            "reload restart both read it (autobot_shared/restart_flush.py). Too short and the caller sees a "
            "dropped connection instead of its 202; too long and the restart is needlessly delayed. When "
            "unset, AUTOBOT_SLM_RESTART_FLUSH_DELAY_SECONDS is still read, so existing deployments keep "
            "their value."
        ),
        component="backend",
        range=(0.0, 60.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PLUGIN_CONFIG_LOOKUP_TIMEOUT_S",
        type=float,
        default=5.0,
        description=(
            "Seconds the backend waits for one plugin's persisted configuration at boot. When the lookup fails, "
            "times out or the stored config no longer fits the plugin's schema, the plugin loads with its "
            "defaults and a warning is logged, rather than failing to load."
        ),
        component="backend",
        range=(0.1, 60.0),
    )
)
