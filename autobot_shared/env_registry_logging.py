# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Logging AUTOBOT_* environment variable registrations.

Split out of ``env_registry.py`` rather than added inline, for the reason
``env_registry_terminal.py`` records: that file sits at its grandfathered
file-size ceiling (#14236) with no slack, and the ratchet forbids raising a
ceiling to make room. #15774 needed four new variables for the log-flood
guard, which no amount of compression fits into zero lines, so the whole
logging component moves here — the three that were already there pay for the
import line this module costs, and the component is more coherent for being
in one place.

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var
from autobot_shared.log_dir import LOGS_DIR_DEFAULT

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOGS_BACKUP_DIR",
        type=str,
        default="backup",
        description="Directory where rotated log archives are written.",
        component="logging",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOGS_DIR",
        type=str,
        default=LOGS_DIR_DEFAULT,  # the one declared default, shared with ssot_config.PathConfig (#20894)
        description=(
            "Primary directory for application log files (#20894). Every deploy route sets it (ansible env "
            "templates and units, docker-compose's /app/logs volume). Unset: $XDG_STATE_HOME/autobot/logs "
            "(~/.local/state/autobot/logs); never inside the source tree. A relative value is anchored at "
            "AUTOBOT_BASE_DIR, never the cwd. AUTOBOT_LOG_DIR is a deprecated alias."
        ),
        component="logging",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_FLOOD_ENABLED",
        type=bool,
        default=True,
        description="Bound how many identical WARNING/ERROR records one call site may emit per window (#15774).",
        component="logging",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_FLOOD_THRESHOLD",
        type=int,
        default=5,
        description="Records one log call site may emit per flood window before the rest are suppressed.",
        component="logging",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_FLOOD_WINDOW_SECONDS",
        type=float,
        default=60.0,
        description="Length of the log-flood suppression window, in seconds.",
        component="logging",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_FLOOD_MAX_KEYS",
        type=int,
        default=2048,
        description="Maximum distinct call sites tracked by the log-flood guard before least-recent eviction.",
        component="logging",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_ONCE_MAX_KEYS",
        type=int,
        default=1024,
        description="Maximum keys the shared log-once helper remembers before forgetting the least recent (#21071).",
        component="logging",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_VIEWER_URL",
        type=str,
        default="http://localhost:5341",
        description="Base URL of the Seq (or compatible) structured-log viewer.",
        component="logging",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_ENV_PURGE_MAX_FILES",
        type=int,
        default=50,
        description="Most log files one env-override log purge scans or rewrites in a pass (#23456).",
        component="logging",
        range=(1, None),
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_ENV_PURGE_MAX_FILE_BYTES",
        type=int,
        default=1073741824,
        description="A log file larger than this many bytes is skipped, and named, by the env-override purge (#23456).",
        component="logging",
        range=(1, None),
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_ENV_PURGE_MAX_CONTINUATION",
        type=int,
        default=20,
        description="Most non-record continuation lines the env-override purge drops after one matched line (#23456).",
        component="logging",
        range=(0, None),
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_ENV_PURGE_MAX_LINE_CHARS",
        type=int,
        default=65536,
        description="Most characters the env-override purge reads at once; longer lines go in chunks (#23456).",
        component="logging",
        range=(256, None),  # a whole line prefix fits the first chunk
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_FORWARDING_QUEUE_SIZE",
        type=int,
        default=10000,
        description="Most log lines held for one forwarding destination; past it new ones are dropped (#24415).",
        component="logging",
        range=(1, None),
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_FORWARDING_SEND_TIMEOUT_S",
        type=float,
        default=10.0,
        description="Seconds one log forwarding connect or send may take, and the wait for queued lines at stop.",
        component="logging",
        range=(0.1, None),
    )
)
