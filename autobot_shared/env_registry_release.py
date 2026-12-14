# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Env var of the release version lookup (#23171).

Registered by import: ``env_registry`` imports this module, as it does its siblings.
"""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RELEASE_INFO_CACHE_TTL_SECONDS",
        type=int,
        default=30,
        description=(
            "Seconds the release version and commit lookup (git) is reused, so the unauthenticated "
            "/api/version route spawns no git process per request (#23171)."
        ),
        component="backend",
    )
)
