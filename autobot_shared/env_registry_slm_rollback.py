# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""SLM rollback (#20214), role-provisioning (#22211), staged-frontend-publish (#22819) and Redis backup and
restore (#24367, #24395) environment variable registrations.

A sibling of ``env_registry_slm.py``, which has no room left under the 600-line ceiling.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="SLM_ROLLBACK_ENABLED",
        type=bool,
        default=False,
        description="Offer the SLM rollback to an earlier commit (api/code_rollback.py). Off until a host test.",
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_ROLLBACK_CANDIDATE_LIMIT",
        type=int,
        default=50,
        description="Newest commits the rollback picker offers (services/rollback_commits.py).",
        component="slm",
        range=(1, 500),
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_ROLLBACK_STATEMENT_TIMEOUT_MS",
        type=int,
        default=10000,
        description="Server-side statement timeout (ms) for the rollback's migration reads (rollback_migrations.py).",
        component="slm",
        range=(1000, 300000),
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_ROLE_PROVISION_RETRY_COOLDOWN_HOURS",
        type=int,
        default=6,
        description=(
            "Hours the fleet update waits before it provisions a role again after an earlier attempt on the "
            "same node (failed, no credential registered, or left stuck at installing). Stops a node whose "
            "provisioning keeps failing being re-provisioned on every update "
            "(services/pending_role_provisioning.py, #22211)."
        ),
        component="slm",
        range=(1, 720),
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_STALE_SYNC_FILES_MAX_PER_PROPOSAL",
        type=int,
        default=200,
        description=(
            "Most files one stale-file cleanup proposal lists (one proposal per old sync location per node); "
            "the rest are proposed after this one is decided (slm_stale_file_actions.py, #22033)."
        ),
        component="slm",
        range=(1, 1000),
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_STALE_SYNC_FILES_SSH_TIMEOUT_SECONDS",
        type=float,
        default=120.0,
        description="Seconds one stale-file listing or removal over ssh may run (stale_sync_remote.py, #22033).",
        component="slm",
        range=(5.0, 900.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="VNC_PORT_WAIT_SECONDS",
        type=int,
        default=60,
        description=(
            "Seconds the vnc role's verify step waits for the RFB and websockify ports after provisioning, "
            "before xrdp removal is allowed (roles/vnc/vars/main.yml, #22211)."
        ),
        component="slm",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="XRDP_PORT_CLOSE_WAIT_SECONDS",
        type=int,
        default=30,
        description=(
            "Seconds the xrdp removal waits for the RDP port to close after the units stop "
            "(roles/xrdp/defaults/main.yml, #22211)."
        ),
        component="slm",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_FRONTEND_PUBLISH_LOCK_WAIT_SECONDS",
        type=int,
        default=900,
        description=(
            "Seconds a staged frontend publish waits for another publish of the same frontend root to "
            "release its lock before it fails, leaving `current` untouched. Read by "
            "services/slm_frontend_build.py, build-publish-slm-frontend.sh and "
            "roles/_shared/tasks/build_publish_slm_frontend.yml (#22819)."
        ),
        component="slm",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLM_REDIS_RESTORE_STEP_TIMEOUT_S",
        type=int,
        default=300,
        description=(
            "Seconds each long step of restoring a Redis backup may take: the copy to the node, its checksum, Redis "
            "stopping, and Redis loading the data. Too short for the data size, a good restore is undone (#24367)."
        ),
        component="slm",
        range=(10, 7200),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLM_REDIS_SAVE_TIMEOUT_S",
        type=int,
        default=300,
        description=(
            "Seconds a Redis backup, and a restore before it stops Redis, waits for Redis to save its data, and before "
            "that for a save that is already running. utils/backup.sh gives it to Redis for handing over a snapshot. "
            "Too short for the data size, none of these is done (#24395, #24401)."
        ),
        component="slm",
        range=(10, 7200),
    )
)
