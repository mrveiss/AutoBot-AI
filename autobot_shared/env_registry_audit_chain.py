# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* registrations for the tamper-evident audit chain (#17219).

A per-component sibling: ``env_registry.py`` and ``env_registry_security.py`` were at their size ceilings.
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_CHAIN_LOCK_TIMEOUT_MS",
        type=int,
        default=5000,
        description=(
            "Milliseconds an audit_logs insert waits for the hash-chain lock before the audit write fails (#17219); "
            "a durable caller then refuses the action rather than hang; read by autobot_shared/audit_chain_writer.py."
        ),
        component="security",
        range=(1, 600000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_VERIFY_BATCH_SIZE",
        type=int,
        default=1000,
        description=(
            "Rows read per batch while verifying the audit_logs hash chain (#17219); "
            "read by autobot-backend/services/audit/integrity.py."
        ),
        component="security",
        range=(1, 100000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_CHAIN_VERIFY_INTERVAL_SECONDS",
        type=int,
        default=3600,
        description=(
            "Seconds between scheduled verifications of the audit_logs rows written since the last clean one (#22005). "
            "Values below 60 are raised to 60; read by autobot-backend/utils/celery_schedules.py."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_CHAIN_FULL_VERIFY_SCHEDULE",
        type=str,
        default="50 2 * * *",
        description=(
            "5-field cron ('m h dom mon dow') for the verification of the whole audit_logs chain (#22005), the only "
            "one that re-reads rows already verified. Default daily at 02:50 UTC; a malformed value falls back to "
            "03:00 UTC with a warning."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_CHAIN_PUBLISH_INTERVAL_SECONDS",
        type=int,
        default=60,
        description=(
            "Seconds between publications of the audit chain head outside the table (#22005). Rows removed before "
            "their head was published cannot be detected. That is normally one interval; after the first start or a "
            "loss of the Redis state it lasts until the next verification publishes a head again. Values below 10 "
            "are raised to 10; read by autobot-backend/utils/celery_schedules.py."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_CHAIN_KEY_PREFIX",
        type=str,
        default="audit_chain",
        description=(
            "Redis key prefix of the published audit chain head, checkpoint, last result and counters (#22005). "
            "Changing it leaves the old head behind: the next verification reports it as rebuilt; read by "
            "autobot-backend/services/audit/chain_head.py."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_CHAIN_SCRAPE_TIMEOUT_SECONDS",
        type=float,
        default=2.0,
        description=(
            "Longest a metrics scrape waits for the audit chain state in Redis before leaving those series out "
            "(#22005). Values below 0.1 are raised to 0.1; read by autobot-backend/services/audit/chain_watch.py."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_VERIFY_MAX_FINDINGS",
        type=int,
        default=200,
        description=(
            "Findings one audit chain verification lists (#22005); past it they are counted by kind only. "
            "Values below 1 are raised to 1; read by autobot-backend/services/audit/integrity.py."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_SECURITY_RETENTION_DAYS",
        type=int,
        default=90,
        description="Days security audit records are kept.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_COMPLIANCE_RETENTION_DAYS",
        type=int,
        default=90,
        description="Days compliance audit records are kept.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_KNOWLEDGE_RETENTION_DAYS",
        type=int,
        default=365,
        description="Days knowledge audit records are kept.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_GOVERNANCE_RETENTION_DAYS",
        type=int,
        default=365,
        description="Days governance audit records are kept.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_ACCEPT_MAX_FINDINGS",
        type=int,
        default=200,
        description=(
            "Open audit chain findings one acceptance can hold (#23983); with more, none can be proposed. "
            "Values below 1 are raised to 1; read by autobot-backend/services/audit/integrity.py."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIT_ACCEPT_MAX_REASON_CHARS",
        type=int,
        default=1000,
        description=(
            "Longest reason an administrator can give for accepting audit chain findings (#23983). "
            "Values below 1 are raised to 1; read by autobot-backend/api/schemas_audit.py."
        ),
        component="security",
    )
)
