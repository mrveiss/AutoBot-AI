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

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_IMPORT_ALLOWLIST",
        type=str,
        default="autobot_tools,asyncio,json,re,math",
        description="Modules sandboxed code may import.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_BUILTINS_ALLOWLIST",
        type=str,
        default=(
            "len,range,enumerate,zip,sorted,reversed,sum,min,max,abs,round,all,any,map,filter,"
            "str,int,float,bool,list,dict,set,tuple,frozenset,bytes,bytearray,repr,format,"
            "isinstance,issubclass,ord,chr,divmod,pow,hex,oct,bin,slice"
        ),
        description="Builtins sandboxed code may use.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_INJECTABLE_TOOLS",
        type=str,
        default=None,
        description="Tools sandboxed code may call. Unset: the tools with the isolated read effect.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_READONLY_TOOLS",
        type=str,
        default=None,
        description="Injectable tools counted as read-only. Unset: the tools with the isolated read effect.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FEATURE_CLAUDE_CODE_EXECUTION",
        type=bool,
        default=False,
        description="Enable the Claude Code execution backend.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_IMAGE",
        type=str,
        default="alpine:3.18",
        description="Container image of a task workspace.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_MEM_LIMIT",
        type=str,
        default="512m",
        description="Memory limit of a task workspace container.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_RUN_AS_UID",
        type=str,
        default="",
        description="User id the task workspace container runs as.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_WS_OUTPUT_CAP_MB",
        type=int,
        default=25,
        description="Most output in MB one workspace exec streams to the client.",
        component="backend",
    )
)
