# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""HTTP client MCP bridge AUTOBOT_* environment variable registrations (#18087, #17827).

Split out of ``env_registry_security.py`` (loaded from its tail) so that file stays under its size limit.
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_HTTP_CLIENT_RATE_LIMIT",
        type=int,
        default=120,
        description=(
            "Requests per 60-second window accepted by the HTTP client MCP bridge, shared by all workers "
            "(#18087). One Redis-backed count across all workers; over it the caller is refused "
            "(HTTP 429, or JSON-RPC -32029 on the MCP server). Fails open while Redis is unreachable."
        ),
        component="security",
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
