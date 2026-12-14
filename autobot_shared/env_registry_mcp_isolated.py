# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Isolated MCP bridge runtime AUTOBOT_* environment variable registrations (#20924).

Split out of ``env_registry_backend.py`` so that file stays under its size limit.
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_ISOLATED_STOP_GRACE_S",
        type=float,
        default=3.0,
        description=(
            "Seconds an isolated MCP bridge worker gets to exit after SIGTERM before SIGKILL, "
            "and the bound on reaping a killed worker (services/mcp_isolated_runtime.py, #20924)."
        ),
        component="backend",
    )
)
