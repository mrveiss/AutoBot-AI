# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""PostgreSQL AUTOBOT_* environment variable registrations (#19320).

Moved out of ``env_registry.py`` (at its size ceiling, #14236) when the defaults
stopped being literals: every default here is read from
``autobot_shared.postgres_identity``, the one home for Postgres database, role
and host values, so the registry cannot disagree with ``ssot_config`` again.

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared import postgres_identity
from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_POSTGRES_DB",
        type=str,
        default=postgres_identity.USERS_DB_NAME,
        description="User-management database name (see postgres_identity).",
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_POSTGRES_HOST",
        type=str,
        default=postgres_identity.USERS_DB_HOST,
        description="PostgreSQL server hostname or IP.",
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_POSTGRES_PASSWORD",
        type=str,
        default="",
        description="PostgreSQL user password.",
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_POSTGRES_PORT",
        type=int,
        default=postgres_identity.DB_PORT,
        description="PostgreSQL server port.",
        component="postgres",
        range=(1, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_POSTGRES_USER",
        type=str,
        default=postgres_identity.USERS_DB_ROLE,
        description="Login role the AutoBot backend uses on the user-management database.",
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_USERS_DATABASE_URL",
        type=str,
        default=None,
        description=(
            "Full SQLAlchemy connection URL for the users database. "
            "Overrides AUTOBOT_POSTGRES_* individual vars when set."
        ),
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_COMPOSE_LEGACY_DB_VARS",
        type=str,
        default="",
        description=(
            "Set by docker-compose.yml only: the deprecated database variable names the operator still sets, "
            "so the SLM can warn about them (#19408). Holds names, never values."
        ),
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_DB_NAME",
        type=str,
        default=postgres_identity.SLM_DB_NAME,
        description="SLM control-plane database name; compose has its own default (see postgres_identity).",
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_POSTGRES_USER",
        type=str,
        default=postgres_identity.SLM_DB_ROLE,
        description="The SLM's login role; on compose a non-default role must already exist (#19408).",
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MIGRATION_CONNECT_TIMEOUT_SECONDS",
        type=int,
        default=10,
        description=(
            "Seconds the SLM migration runner waits to connect to PostgreSQL before it reports failure (#18056)."
        ),
        component="postgres",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SECRET_DELETE_LOCK_TIMEOUT_MS",
        type=int,
        default=5000,
        description=(
            "Milliseconds a secret delete waits for the secret's row lock before it gives up with a 503 and a "
            "Retry-After header; the lock serializes the dependents check against a dependent being registered "
            "(api/secrets_guarded_delete.py, #21039). Raising it tolerates a slower concurrent registration; "
            "lowering it frees the pool connection sooner."
        ),
        component="postgres",
        range=(100, 60000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SECRET_DUPLICATE_MAX_GROUPS_PER_REQUEST",
        type=int,
        default=5,
        description=(
            "Most duplicated secret groups one POST /api/admin/secret-duplicates/requests verifies and proposes; "
            "each copy is probed against its target in turn, so the request stays short. The response reports how "
            "many groups remain; the admin calls again (services/secret_duplicate_proposals.py, #17850). "
            "Raising it makes one request slower; lowering it means more calls."
        ),
        component="postgres",
        range=(1, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SECRET_UNIQUE_LOCK_TIMEOUT_MS",
        type=int,
        default=5000,
        description=(
            "Milliseconds the ALTER TABLE that adds the secrets (owner_vault, name) uniqueness constraint waits for "
            "its ACCESS EXCLUSIVE lock before giving up (migrations/secret_unique.py, #17850). A timeout is logged by "
            "type and the next startup retries. Raising it waits longer behind a long-running query while every other "
            "query on secrets queues behind the ALTER."
        ),
        component="postgres",
        range=(100, 60000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DB_INIT_MAX_ATTEMPTS",
        type=int,
        default=5,
        description=(
            "Attempts the backend and the SLM each make to reach a database at startup before they give up "
            "(#12293, #23429). Only a transient fault is retried; a credential or missing-database fault fails "
            "fast on the first attempt."
        ),
        component="postgres",
        range=(1, None),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DB_INIT_RETRY_DELAY_SECONDS",
        type=float,
        default=3.0,
        description=(
            "Seconds between the startup attempts of the backend and the SLM to reach a database (#12293, #23429)."
        ),
        component="postgres",
        range=(0.0, None),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_USERS_DB_HEALTH_TIMEOUT_SECONDS",
        type=float,
        default=1.5,
        description=(
            "Seconds a users-database health check may take before it is reported unhealthy (#23431). Below the 2 "
            "seconds the backend gives each health probe, so the answer names the database."
        ),
        component="postgres",
        range=(0.0, 1.9),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DB_DRIVER_TIMEOUT_SECONDS",
        type=float,
        default=10.0,
        description=(
            "Seconds asyncpg waits to connect, and per command, on the pooled users-database engine (#10491, #23391): "
            "bounds pool_pre_ping so a dropped idle connection fails fast instead of hanging on the dead socket."
        ),
        component="postgres",
        range=(1.0, 600.0),
    )
)
