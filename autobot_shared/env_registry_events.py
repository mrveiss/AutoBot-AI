# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Event-delivery AUTOBOT_* environment variables, split out of ``env_registry`` (#23255).

The ``events`` component moved here from ``env_registry.py`` (which is at its size ceiling) so the
per-client send bounds could be registered. Importing this module registers them.
"""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHANNEL_SEQ_KEY_PREFIX",
        type=str,
        default="autobot:events:seq:",
        description=("Redis key prefix for per-channel live-event sequence counters."),
        component="events",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHANNEL_STREAM_KEY_PREFIX",
        type=str,
        default="autobot:events:channel:",
        description=("Redis key prefix for per-channel live-event replay streams."),
        component="events",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHANNEL_STREAM_MAX_ENTRIES",
        type=int,
        default=1000,
        description=(
            "Events retained per channel for reconnect replay. A client whose "
            "last_event_id has fallen outside this window is told to resync "
            "rather than handed a partial history."
        ),
        component="events",
        range=(1, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHANNEL_STREAM_TTL_SECONDS",
        type=int,
        default=86400,
        description=("Idle expiry for a per-channel replay stream, so session and chat channels do not accumulate."),
        component="events",
        range=(60, 2592000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WS_CLIENT_QUEUE_MAX",
        type=int,
        default=256,
        description=(
            "Messages queued per live-event / broadcast WebSocket client before the client is "
            "treated as stalled, dropped and closed (#23255)."
        ),
        component="events",
        range=(1, 100000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WS_CLIENT_SEND_TIMEOUT_S",
        type=float,
        default=5.0,
        description="Seconds one send to a WebSocket client may take before it is dropped and closed (#23255).",
        component="events",
        range=(0.1, 300.0),
    )
)
