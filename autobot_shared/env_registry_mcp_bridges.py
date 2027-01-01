# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""MCP bridge AUTOBOT_* environment variable registrations: isolated bridge workers (#20924), the HTTP client
bridge (#18087, #17827) and the approval grant (#23347).

The isolated-worker var was split out of ``env_registry_backend.py`` and the HTTP client vars out of
``env_registry_security.py``, so both files stay under their size limit.
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_APPROVAL_GRANT_TTL_SECONDS",
        type=int,
        default=30,
        description=(
            "Seconds the single-use grant for a person-approved MCP bridge call stays valid "
            "(services/mcp_approval_grant.py, #23347). Covers one in-process bridge round trip."
        ),
        component="security",
    )
)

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
        name="AUTOBOT_MCP_ISOLATED_START_ALLOWANCE_S",
        type=float,
        default=60.0,
        description=(
            "Extra seconds the first request to a freshly started isolated MCP bridge worker gets, "
            "for the worker's bridge import (services/mcp_isolated_runtime.py, #22474)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_CALL_CONTEXT_TIMEOUT_S",
        type=float,
        default=15.0,
        description=(
            "Seconds the backend may take to read what goes with a worker-run MCP call, before the call is sent "
            "without it (services/mcp_isolated_runtime.py, #24191)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_ISOLATED_FAULT_WINDOW_S",
        type=float,
        default=600.0,
        description=(
            "Seconds after which earlier isolated MCP bridge worker faults stop counting toward "
            "MCP_BRIDGE_RESTART_MAX (services/mcp_isolated_runtime.py, #22474)."
        ),
        component="backend",
    )
)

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

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_SCREEN_MAX_CHARS",
        type=int,
        default=200_000,
        description=(
            "Characters of one MCP server answer or tool definition that the content check reads; longer text is "
            "withheld whole (skills/sync/mcp_client.py, #23752). Clamped to 1000-4000000."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_BINARY_MAX_CHARS",
        type=int,
        default=20_000_000,
        description=(
            "Base64 characters of images, audio or blobs one MCP answer may carry; more is withheld whole "
            "(security/mcp_binary_fields.py, #23752). Clamped to 1000-100000000."
        ),
        component="security",
    )
)
