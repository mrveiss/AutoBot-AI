# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Terminal AUTOBOT_* environment variable registrations.

Split out of ``env_registry.py`` rather than added inline (#14961) — that
file was already at its grandfathered file-size ceiling (#14236) with no
slack, so a same-file addition would have required raising the ceiling,
which the ratchet forbids. ``env_registry_testing.py`` was relocated out at
the same time to free the room this file's own import line needs; see that
module's docstring.

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).

Closes GH#7081.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TERMINAL_SESSION_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "TTL for terminal:session_config:* Redis keys — the cross-worker terminal "
            "session registry (services/terminal_session_store.py, #14961). A session "
            "config outlives the connection it was created for (the WebSocket may attach "
            "on a different uvicorn worker, or reconnect after one), so this is deliberately "
            "generous: 24h matches the sibling chat:session:* cache TTL "
            "(chat_history/cache.py) rather than the lifetime of any single PTY process."
        ),
        component="terminal",
        range=(60, 604800),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKFLOW_COMMAND_TIMEOUT_S",
        type=int,
        default=300,
        description=(
            "Seconds a workflow command step may run before its whole process group is killed "
            "and the step fails with exit code 124 (#19807). Raising it gives slow allowlisted commands more time; "
            "lowering it kills stuck commands sooner (services/workflow_automation/command_step.py)."
        ),
        component="terminal",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKFLOW_COMMAND_MAX_OUTPUT_BYTES",
        type=int,
        default=1048576,
        description=(
            "Bytes of stdout, and separately of stderr, a workflow command step keeps; the rest is "
            "read and discarded and the step result is marked truncated (#19807). Raising it keeps "
            "more of a chatty command's output in memory and in the step result "
            "(services/workflow_automation/command_step.py)."
        ),
        component="terminal",
        range=(1024, 104857600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKFLOW_COMMAND_CWD",
        type=str,
        default="",
        description=(
            "Directory workflow command steps run in (#19807). Empty means a dedicated "
            "'autobot-workflow-commands' directory under the system temp directory, created on "
            "first use, so a step does not start inside the application tree "
            "(services/workflow_automation/command_step.py)."
        ),
        component="terminal",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLM_KEY_PROBE_TIMEOUT_SECONDS",
        type=float,
        default=10.0,
        description=(
            "Wall-clock ceiling on the SSH key-access probe that runs before a stored SSH password's deletion is "
            "proposed (inline in enrollment) and again before it is deleted (#20046). The probe is killed at the "
            "ceiling and counts as failed, so a hung node delays enrollment by at most this long and the proposal "
            "waits for a later enrollment."
        ),
        component="slm",
        range=(2.0, 60.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_CLAIM_WRITE_TTL_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds a terminal session's approval claim lasts before its approval is persisted, "
            "so a worker dying in that window frees the session by itself (#20059)."
        ),
        component="execution",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SECURE_COMMAND_TIMEOUT_S",
        type=int,
        default=300,
        description=(
            "Seconds a command run without its own policy (the secure command path and the attended shell) "
            "may take before its whole process group is killed and it fails with exit code 124 (#20740). "
            "Raising it gives slow commands more time; lowering it kills stuck ones sooner "
            "(utils/command_utils.py)."
        ),
        component="terminal",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SSH_PORT",
        type=int,
        default=22,
        description=(
            "Fallback SSH port for every node whose row names none (autobot_shared/ssot_ssh.py "
            "effective_ssh_port, #22391). A node with its own port keeps it; unset, nodes without one use 22. "
            "New rows from models/database, main, replication and setup_wizard still store 22 (#22391)."
        ),
        component="terminal",
        range=(1, 65535),
    )
)
