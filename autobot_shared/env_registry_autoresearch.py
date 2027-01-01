# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_EXP_* training parameters autoresearch hands to its training script (#15719)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_MAX_STEPS",
        type=int,
        default=None,
        description="Autoresearch training parameter max_steps. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_LEARNING_RATE",
        type=float,
        default=None,
        description="Autoresearch training parameter learning_rate. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_BATCH_SIZE",
        type=int,
        default=None,
        description="Autoresearch training parameter batch_size. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_BLOCK_SIZE",
        type=int,
        default=None,
        description="Autoresearch training parameter block_size. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_N_LAYER",
        type=int,
        default=None,
        description="Autoresearch training parameter n_layer. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_N_HEAD",
        type=int,
        default=None,
        description="Autoresearch training parameter n_head. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_N_EMBD",
        type=int,
        default=None,
        description="Autoresearch training parameter n_embd. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_DROPOUT",
        type=float,
        default=None,
        description="Autoresearch training parameter dropout. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_WARMUP_STEPS",
        type=int,
        default=None,
        description="Autoresearch training parameter warmup_steps. Unset: the training script's own default.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXP_WEIGHT_DECAY",
        type=float,
        default=None,
        description="Autoresearch training parameter weight_decay. Unset: the training script's own default.",
        component="backend",
    )
)
