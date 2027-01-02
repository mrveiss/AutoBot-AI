# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Durable channel-event-stream tuning constants (#14817, #14818).

Every value is env-var backed at module import so nothing here is hard-coded at
a call site, per the project's TTL/config rule.
"""

import os

from autobot_shared.env_utils import env_float_clamped, env_int_clamped

# Redis key prefixes for per-channel sequence allocation and replay storage.
CHANNEL_SEQ_KEY_PREFIX: str = os.getenv("AUTOBOT_CHANNEL_SEQ_KEY_PREFIX", "autobot:events:seq:")
CHANNEL_STREAM_KEY_PREFIX: str = os.getenv("AUTOBOT_CHANNEL_STREAM_KEY_PREFIX", "autobot:events:channel:")

# How many events are retained per channel for replay.  A client whose
# last_event_id has fallen out of this window is told to resync rather than
# handed a partial history. Bounds match the AUTOBOT_CHANNEL_STREAM_MAX_ENTRIES
# EnvVarSpec range= in autobot_shared/env_registry.py.
CHANNEL_STREAM_MAX_ENTRIES: int = env_int_clamped("AUTOBOT_CHANNEL_STREAM_MAX_ENTRIES", 1000, 1, 1000000)

# Idle channel streams expire so per-session and per-chat channels do not
# accumulate in Redis forever. Bounds match the AUTOBOT_CHANNEL_STREAM_TTL_SECONDS
# EnvVarSpec range= in autobot_shared/env_registry.py.
CHANNEL_STREAM_TTL_SECONDS: int = env_int_clamped("AUTOBOT_CHANNEL_STREAM_TTL_SECONDS", 86400, 60, 2592000)

# The pub/sub channel on which the backend's processes pass each other live events and workflow
# notices (#24508). It is a channel, not a key: nothing is stored under this name. The relay appends
# the Redis database number, because pub/sub itself ignores it.
LIVE_RELAY_CHANNEL: str = f"{CHANNEL_STREAM_KEY_PREFIX}relay"


def _relay_seconds(name: str, default: float) -> float:
    """One relay interval. Bounds match the EnvVarSpec range= in autobot_shared/env_registry_events.py."""
    return env_float_clamped(name, default, 0.1, 300.0, positive_finite=True)


# The listener's wait before it tries Redis again, doubled after each failure up to the maximum.
LIVE_RELAY_RETRY_SECONDS: float = _relay_seconds("AUTOBOT_LIVE_RELAY_RETRY_SECONDS", 2.0)
LIVE_RELAY_RETRY_MAX_SECONDS: float = _relay_seconds("AUTOBOT_LIVE_RELAY_RETRY_MAX_SECONDS", 60.0)

# How often the subscription is pinged, and how long the answer may take before it counts as lost.
# The ping stays below Redis' default socket timeout, so an idle subscription is never read that long.
LIVE_RELAY_PING_SECONDS: float = _relay_seconds("AUTOBOT_LIVE_RELAY_PING_SECONDS", 3.0)
LIVE_RELAY_PING_WAIT_SECONDS: float = _relay_seconds("AUTOBOT_LIVE_RELAY_PING_WAIT_SECONDS", 5.0)

# Resource subscriptions one caller may hold in a process; the oldest ends when one more is made (#24551).
MCP_SUBSCRIPTIONS_PER_CALLER: int = env_int_clamped("AUTOBOT_MCP_SUBSCRIPTIONS_PER_CALLER", 64, 1, 10000)
