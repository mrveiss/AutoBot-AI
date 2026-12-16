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

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_HTTP_CLIENT_MAX_REDIRECTS",
        type=int,
        default=3,
        description=(
            "Most redirects the HTTP client MCP bridge follows for one request (#17827). Every hop is "
            "re-checked against the domain allowlist and the SSRF guard before it connects; a chain "
            "longer than this is refused (HTTP 403). 0 refuses any redirect. Clamped to 0-10."
        ),
        component="security",
    )
)
