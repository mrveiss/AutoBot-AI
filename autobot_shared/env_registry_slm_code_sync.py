# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""SLM code-sync environment variable registrations: subprocess timeouts and kept packages (#15710, #18056).

One home for the timeouts ``autobot-slm-backend/api/code_sync_paths.py`` reads, so a code-sync timeout and its
registration sit together. Split out of ``env_registry_slm.py``, which sits just under the 600-line ceiling.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

# --- #15710: os.environ.get-wrapped code-sync/venv-reconcile timeouts, sized
# but never registered because the registry checker only ever saw os.getenv
# and the env_utils helpers, not os.environ.get. -----------------------------

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NPM_INSTALL_TIMEOUT",
        type=float,
        default=300.0,
        description=(
            "Timeout, in seconds, for `npm ci` (dependency install) during a "
            "frontend component sync. A Windows-generated package-lock.json "
            "read over WSL can be slow, which is why the default matches pip's. "
            "Raising it tolerates a slower install; lowering it fails a stuck "
            "install sooner (autobot-slm-backend/api/code_sync.py, #11351)."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NPM_BUILD_TIMEOUT",
        type=float,
        default=300.0,
        description=(
            "Timeout, in seconds, for `npm run <build>` (the vite build step) "
            "during a frontend component sync. Raising it tolerates a slower "
            "build; lowering it fails a stuck build sooner (autobot-slm-backend/api/code_sync.py, "
            "#11351)."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PYTHON_PROVISION_TIMEOUT",
        type=float,
        default=600.0,
        description=(
            "Timeout, in seconds, for the interpreter-provisioning playbook run during a drift "
            "resolve. Raising it tolerates a slow install; lowering it fails a stuck one sooner. "
            "The timeout message reports this value (autobot-slm-backend/api/code_sync_paths.py, #18056). "
            "The sudoers grant for the playbook covers values from 120 to 10000 (#23744)."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PG_DUMP_TIMEOUT",
        type=float,
        default=300.0,
        description=(
            "Timeout, in seconds, for the pre-update `pg_dump` backup of a component database. "
            "The timeout message reports this value (autobot-slm-backend/api/code_sync_paths.py, #18056)."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SYNC_OPTIONAL_CMD_TIMEOUT_S",
        type=int,
        default=900,
        description=(
            "Seconds, at least 1, an optional post-sync step (the media libraries) may run; its failure "
            "never fails the sync (services/post_sync_timeouts.py, #23661)."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SYNC_ROLE_RESPONSE_WAIT_S",
        type=int,
        default=15,
        description=(
            "Seconds a role sync request waits for the sync before it answers that it is still running; keep it "
            "below the browser's request limit (services/post_sync_timeouts.py, #23661)."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_CODE_PACKAGES_KEPT",
        type=int,
        default=3,
        description="Newest agent code packages the SLM keeps on disk (services/code_distributor.py, #15334).",
        component="slm",
        range=(1, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_CODE_PACKAGE_MIN_AGE_SECONDS",
        type=int,
        default=1800,
        description="An agent code package handed out more recently than this is never removed (#15334).",
        component="slm",
        range=(60, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SYNC_COPY_WAIT_S",
        type=int,
        default=900,
        description=(
            "Seconds, at least 1, a restore or a service restart waits for a file copy that is still writing the "
            "same directory. A copy still running then is stopped, and the step log says so "
            "(autobot-slm-backend/api/_tree_copies.py, #23746)."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SYNC_COPY_STALL_S",
        type=int,
        default=120,
        description=(
            "Seconds, at least 1, without any data after which a file copy from another machine ends by itself; "
            "also the limit for making its connection (autobot-slm-backend/api/_tree_copies.py, #23746)."
        ),
        component="slm",
    )
)
