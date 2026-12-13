# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The workspaces-root env var (#23105), registered apart from the large backend registry."""

from autobot_shared.env_registry import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACES_DIR",
        type=str,
        default="",
        description=(
            "Root of the per-session workspaces (<root>/<company>/<session>) a chat's agent commands and terminals "
            "run in (#23105). Must be outside the installation root; relative paths resolve against the base "
            "directory. Empty: no session gets a workspace, so no chat or terminal command runs."
        ),
        component="backend",
    )
)
