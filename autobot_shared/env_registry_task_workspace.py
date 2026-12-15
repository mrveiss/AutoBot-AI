# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The per-task git worktree workspace's git timeout (#16218); imported by ``env_registry_agent_tools``, so
``env_registry.py`` (at its size limit) loads it without a line of its own."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_GIT_TIMEOUT_SECONDS",
        type=int,
        default=600,
        description=(
            "Seconds a task workspace's `git worktree add` or `git worktree remove` may run before it is "
            "abandoned (#16218). A checkout of a large repository can take minutes, so this is well above the "
            "git probe timeout (AUTOBOT_GIT_PROBE_TIMEOUT_SECONDS); an abandoned add fails the allocation."
        ),
        component="backend",
        range=(30, 3600),
    )
)
