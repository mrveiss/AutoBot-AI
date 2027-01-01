# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* variables that name a directory or a file, and their size caps (#15719)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var
from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BASE_DIR",
        type=str,
        default=None,
        description=(
            "Install root of this process. Unset: the project root; a deployed node's tools use the fleet install "
            "root."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_SOURCE",
        type=str,
        default=None,
        description="Checkout the fleet is updated from. Unset: the project root.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PROJECT_ROOT",
        type=str,
        default=None,
        description="Names the project root. Unset: found by walking up from the shared package.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DATA_DIR",
        type=str,
        default="data",
        description="Directory for data files, relative to the install root unless absolute.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STORAGE_DIR",
        type=str,
        default=None,
        description="Directory of conversation files on a node; the backend role's backup script copies it.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_DIR",
        type=str,
        default="",
        description="Deprecated name of AUTOBOT_LOGS_DIR, still read when that is unset (#20894).",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ENV_PATH",
        type=str,
        default=".env",
        description="The .env file the startup validation reads.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_CACHE_DIR",
        type=str,
        default=f"{FLEET_INSTALL_ROOT}/cache",
        description="Where the SLM caches fetched code.",
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DB_BACKUP_DIR",
        type=str,
        default=f"{FLEET_INSTALL_ROOT}/db-backups",
        description="Where the SLM writes database backups before an update.",
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SNAPSHOT_DIR",
        type=str,
        default=f"{FLEET_INSTALL_ROOT}/snapshots",
        description="Where the SLM keeps code snapshots for rollback.",
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CLAUDE_MEMORY_DIR",
        type=str,
        default=None,
        description=(
            "Memory directory the importer reads. Unset: the one under ~/.claude/projects named after the project "
            "root."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TOOL_OUTPUT_SPILL_ROOT",
        type=str,
        default=None,
        description=(
            "Where oversized tool output is spilled. Unset: tool_output_spill under the data directory. A set "
            "directory is never swept."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TEE_DIR",
        type=str,
        default=None,
        description="Where unfiltered tool output is kept. Unset or blank: ~/.local/share/autobot/tee.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TEE_MAX_TOTAL_MB",
        type=int,
        default=256,
        description="Size cap in MB of the kept tool output directory.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_HEALTH_REPORT_PATH",
        type=str,
        default=None,
        description=(
            "Where the daily health check writes its report. Unset: autobot-health-check.md in the temporary "
            "directory."
        ),
        component="tooling",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRUST_AUDIT_DB",
        type=str,
        default=None,
        description="SQLite file of the A2A trust audit. Unset: a2a_trust_audit.db under the data directory.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_REPO_ROOT",
        type=str,
        default=None,
        description="Repository task worktrees are made from. Unset: the checkout holding the backend.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_INTEGRITY_MANIFEST_PATH",
        type=str,
        default="",
        description="File manifest the integrity check compares with.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_INTEGRITY_CHECK_ENABLED",
        type=bool,
        default=False,
        description="Check the installed files against the integrity manifest.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHATS_DIRECTORY",
        type=str,
        default="",
        description="Filesystem path where chat session files are stored.",
        component="chat",
    )
)
