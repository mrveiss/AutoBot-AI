# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Agent code-execution env vars, moved from ``env_registry`` (#17920)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_APPROVAL_POLL_SECONDS",
        type=int,
        default=2,
        description=("Seconds between polls while waiting for a code-execution approval decision."),
        component="execution",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_APPROVAL_WAIT_SECONDS",
        type=int,
        default=1800,
        description=(
            "Seconds a code-execution request waits for approval before expiring. Expiry is "
            "a decision the caller can act on, not a side effect of how long a coroutine "
            "lives (GH#11568)."
        ),
        component="execution",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_AUTOAPPROVE_READONLY",
        type=bool,
        default=True,
        description=(
            "Auto-approve code-execution calls limited to the read-only tool set. The "
            "eligible set is fixed in code, not configurable here (GH#11568, GH#11662)."
        ),
        component="execution",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_ENABLED",
        type=bool,
        default=False,
        description=("Master switch for the compose/code-execution tool. Ships off (GH#11568)."),
        component="execution",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_MAX_SCRIPT_RETRIES",
        type=int,
        default=1,
        description=("How many times a failed generated script may be retried within one " "code-execution call."),
        component="execution",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_MAX_TOOL_CALLS",
        type=int,
        default=50,
        description=(
            "Ceiling on tool calls a single code-execution script may make, bounding a "
            "runaway loop inside the sandbox."
        ),
        component="execution",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_TIMEOUT_SECONDS",
        type=int,
        default=120,
        description=("Seconds a compose-tool sandbox execution may run (GH#11568)."),
        component="execution",
    )
)
