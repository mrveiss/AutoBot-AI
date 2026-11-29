# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* variable for fallback chains keyed on a model name an env var name cannot spell (#20273)."""

from autobot_shared.env_registry import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FALLBACK_CHAINS",
        type=str,
        default=None,
        description=(
            "JSON object mapping a primary model name to its fallback spec, for a model whose name an "
            "`AUTOBOT_FALLBACK_CHAIN_<MODEL>` variable name cannot spell (a `.` or `:` as in "
            '`llama3.1:8b`, or an upper-case name). Example: `{"llama3.1:8b": "ollama:llama3.2:3b,openai:gpt-4.1"}`. '
            "Keys are used verbatim (matched case-insensitively); each value is the same comma-separated "
            "`[provider:]model` list the per-model variable takes. A key set both here and as "
            "`AUTOBOT_FALLBACK_CHAIN_<MODEL>` takes the value from this variable. Unset or invalid JSON: "
            "only the per-model variables apply (an invalid value is logged as an error)."
        ),
        component="llm",
    )
)
