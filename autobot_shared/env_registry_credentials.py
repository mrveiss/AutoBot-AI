# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* connection strings, sign-in secrets and the switches of the credential store (#15719)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SECRETS_UNIFIED_READ",
        type=bool,
        default=True,
        description="Read connector credentials from the vault first; false is an operator rollback.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SECRETS_UNIFIED_WRITE",
        type=bool,
        default=True,
        description="Mirror every connector credential write into the vault; false is an operator rollback.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_GRANT_REPORT_DATABASE_URL",
        type=str,
        default="",
        description="Database URL of the permission grant report.",
        component="tooling",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_OAUTH_ANTHROPIC_CLIENT_SECRET",
        type=str,
        default="",
        description="OAuth client secret of the Anthropic provider sign-in.",
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_OAUTH_HUGGINGFACE_CLIENT_SECRET",
        type=str,
        default="",
        description="OAuth client secret of the Hugging Face provider sign-in.",
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_OAUTH_OPENAI_CLIENT_SECRET",
        type=str,
        default="",
        description="OAuth client secret of the OpenAI provider sign-in.",
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SMTP_PASSWORD",
        type=str,
        default="",
        description="Password for the mail server.",
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REDIS_URL",
        type=str,
        default="",
        description="Redis URL. The startup check requires it in a deployed .env.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REDIS_ENABLED",
        type=bool,
        default=True,
        description="Use Redis.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REDIS_DB_TASKS",
        type=int,
        default=None,
        description="Old name of the workflows Redis database number, read by the dynamic inventory.",
        component="backend",
    )
)
