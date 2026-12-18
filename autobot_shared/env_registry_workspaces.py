# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The workspace env vars (#23105) and the Company OS secrets master key (#23110), registered apart from the large
backend registry."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACES_DIR",
        type=str,
        default="",
        description=(
            "Root of the per-session workspaces (<root>/<company>/<session>) a chat's agent commands and terminals "
            "run in (#23105). Must be outside the installation root; relative paths resolve against the base "
            "directory. Empty: no session gets a workspace, so no chat or terminal command runs. In the "
            "compose deployment the volume mount and the image's directory ownership follow this value, so "
            "REBUILD THE IMAGE when you change it (docker compose build)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="LLC_WORKSPACE_LEASE_TTL_SECONDS",
        type=int,
        default=4 * 60 * 60,
        description="How long a workspace lease lives without a renewal, in seconds (#16818, #23105).",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="LLC_WORKSPACE_HEARTBEAT_SECONDS",
        type=int,
        default=4 * 60 * 60 // 8,
        description=(
            "How often a worker renews the lease of a workspace a live shell uses (#23105). Default: one eighth of "
            "the lease TTL; clamped to 1 .. TTL-1 seconds."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="LLC_WORKSPACE_RELEASE_RETRY_SECONDS",
        type=int,
        default=60,
        description=(
            "How long a failed workspace-lease release waits before it is retried (#23105); never longer than "
            "LLC_WORKSPACE_HEARTBEAT_SECONDS. Clamped to 1 .. 3600 seconds."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="LLC_RUN_LEASE_MARGIN_SECONDS",
        type=int,
        default=30 * 60,
        description=(
            "How much longer than the run-stall timeout (LLC_RUN_STALL_TIMEOUT_SECONDS) a run's workspace lease "
            "lives, in seconds (#23221): the stall sweep releases a stalled run's lease before it can expire and "
            "be granted to another agent mid-run. Clamped to 60 .. 86400 seconds."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="LLC_SECRET_MASTER_KEY",
        type=str,
        default="",
        description=(
            "Master key that encrypts the Company OS secrets store (llc/services/secret.py, #23110). Secret: the "
            "SLM role writes it once into the secrets file and never rotates it. Unset or empty: the secrets API "
            "answers 503 with a fixed reason and stores nothing. No default."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OVERSEER_DISCONNECT_CANCEL_WAIT_S",
        type=float,
        default=10.0,
        description=(
            "Seconds an overseer socket disconnect waits for its cancelled query to stop its command (Ctrl+C or "
            "process kill) before it releases the chat's workspace hold anyway (api/overseer_handlers.py, #23105)."
        ),
        component="backend",
    )
)
