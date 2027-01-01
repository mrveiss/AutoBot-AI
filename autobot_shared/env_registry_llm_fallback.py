# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* variable for fallback chains keyed on a model name an env var name cannot spell (#20273)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FALLBACK_CHAINS",
        type=str,
        default=None,
        description=(
            "JSON object mapping a primary model name to its fallback spec, for a model whose name an "
            "`AUTOBOT_FALLBACK_CHAIN_<MODEL>` variable name cannot spell (a `.` or `:`, as in an Ollama tag, "
            'or an upper-case name). Example: `{"<model>": "<provider>:<model>,<model>"}`. '
            "Keys are used verbatim (matched case-insensitively); each value is the same comma-separated "
            "`[provider:]model` list the per-model variable takes. A key set both here and as "
            "`AUTOBOT_FALLBACK_CHAIN_<MODEL>` takes the value from this variable. Unset or invalid JSON: "
            "only the per-model variables apply (an invalid value is logged as an error)."
        ),
        component="llm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_PROVIDER",
        type=str,
        default="ollama",
        description="Default LLM provider.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_FAILSAFE_MODEL",
        type=str,
        default=None,
        description="First model of the failsafe. Unset: taken from the tier table.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_FAILSAFE_SECONDARY_MODEL",
        type=str,
        default=None,
        description="Stand-in failsafe model; must differ from the first. Unset: taken from the tier table.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_HEADROOM_FLOOR",
        type=float,
        default=0.05,
        description="Share of a provider's rate limit below which headroom routing avoids it.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_HEADROOM_MAX_AGE_SECONDS",
        type=float,
        default=120.0,
        description="Age after which a headroom reading is ignored.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_ROUTING_STRATEGY",
        type=str,
        default="complexity",
        description="Tiered routing strategy: complexity, cost or latency. Unset: the configured strategy.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CLASSIFICATION_CACHE_TTL",
        type=int,
        default=300,
        description="Seconds a request classification is cached.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CONTEXT_OVERFLOW_MODE",
        type=str,
        default="auto",
        description="What happens when a chat nears its context limit.",
        component="backend",
    )
)
