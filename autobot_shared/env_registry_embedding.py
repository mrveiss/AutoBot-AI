# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Embedding model, switch and probe env vars, moved from ``env_registry_knowledge`` (#17920)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_OVERRIDE_CACHE_SECONDS",
        type=float,
        default=5.0,
        description=(
            "Seconds each process caches the user's embedding-model override (Redis key "
            "autobot:kb:embedding_model) before re-reading it, so a switch reaches every reader "
            "within this window; read by autobot_shared/embedding_model.py (#19377)."
        ),
        component="knowledge",
        range=(0.0, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_SPACE_CHECK_SECONDS",
        type=float,
        default=5.0,
        description=(
            "Seconds between a knowledge-base process's checks for an embedding-model switch made "
            "in another process; on a newer generation it rebinds its collection, write buffer and "
            "embed model (knowledge/embedding_space_binding.py, #19379)."
        ),
        component="knowledge",
        range=(0.0, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_SWITCH_BATCH_SIZE",
        type=int,
        default=64,
        description=(
            "Facts re-embedded per call to the embedding provider while an embedding-model switch "
            "rebuilds the knowledge base into a new collection (knowledge/embedding_switch.py, #19379)."
        ),
        component="knowledge",
        range=(1, 1000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_SWITCH_STALE_SECONDS",
        type=float,
        default=300.0,
        description=(
            "Seconds without a heartbeat after which a running embedding-model switch is stale (its "
            "worker presumed dead): its Redis lock expires, the status reads stale, and a new start or a "
            "cancel recovers (knowledge/embedding_switch.py, #19379)."
        ),
        component="knowledge",
        range=(30.0, 86400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_SWITCH_DEADLINE_SECONDS",
        type=float,
        default=21600.0,
        description=(
            "Overall deadline for an embedding-model switch, from start to cutover; a build past it fails"
            " and leaves the active model and collection unchanged (knowledge/embedding_switch.py, "
            "#19379)."
        ),
        component="knowledge",
        range=(60.0, 604800.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_SWITCH_SETTLE_MARGIN_SECONDS",
        type=float,
        default=2.0,
        description=(
            "Seconds added to the override cache and space-check windows while an embedding-model switch "
            "waits, after cutover, for every process to rebind before its final replay "
            "(knowledge/embedding_switch.py, #19379)."
        ),
        component="knowledge",
        range=(0.0, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_SWITCH_REPLAY_ROUNDS",
        type=int,
        default=5,
        description=(
            "Rounds an embedding-model switch replays writes made during the build, until none are "
            "pending and the new collection holds one vector per fact, before it gives up without "
            "switching (knowledge/embedding_switch.py, #19379)."
        ),
        component="knowledge",
        range=(1, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_PROBE_TIMEOUT_SECONDS",
        type=int,
        default=60,
        description=(
            "Seconds one background test embedding by the embedding_model health probe may run "
            "before it is abandoned and recorded as 'timed out'; read by "
            "api/embedding_model_health.py (#18834)."
        ),
        component="knowledge",
        range=(1, 600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EMBEDDING_PROBE_TTL_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds a background test embedding of the configured embedding model stays valid "
            "for the embedding_model health probe before it is re-run; read by "
            "api/embedding_model_health.py (#18834)."
        ),
        component="knowledge",
        range=(10, 86400),
    )
)
