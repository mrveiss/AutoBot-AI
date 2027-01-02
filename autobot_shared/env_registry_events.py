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
        name="AUTOBOT_LIVE_RELAY_RETRY_SECONDS",
        type=float,
        default=2.0,
        description=(
            "Seconds the backend waits before it tries to listen again for the live events of its "
            "other processes, after it lost Redis (#24508)."
        ),
        component="events",
        range=(0.1, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LIVE_RELAY_RETRY_MAX_SECONDS",
        type=float,
        default=60.0,
        description=(
            "Longest wait between the live-event listener's attempts to reach Redis again; the wait "
            "doubles up to it (#24508)."
        ),
        component="events",
        range=(0.1, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LIVE_RELAY_PING_SECONDS",
        type=float,
        default=3.0,
        description=("How often the live-event listener pings its Redis subscription (#24508)."),
        component="events",
        range=(0.1, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LIVE_RELAY_PING_WAIT_SECONDS",
        type=float,
        default=5.0,
        description=("Seconds the answer to that ping may take before the subscription counts as lost (#24508)."),
        component="events",
        range=(0.1, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_SUBSCRIPTIONS_PER_CALLER",
        type=int,
        default=64,
        description=("MCP resource subscriptions one caller may hold; the oldest ends when one more is made (#24551)."),
        component="events",
        range=(1, 10000),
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

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TURN_QUEUE_MAX",
        type=int,
        default=2000,
        description=(
            "Messages buffered between a chat turn and its SSE consumer. Progress messages are dropped "
            "oldest-first at the bound; content is never dropped (#23256)."
        ),
        component="events",
        range=(1, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVENT_STREAM_MAX_LENGTH",
        type=int,
        default=10000,
        description=("Approximate MAXLEN of the main Redis event stream, with the events of all tasks (#14894)."),
        component="events",
        range=(1, 10000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVENT_STREAM_TASK_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "Seconds a per-task Redis event stream lives after its last event (#14894). An event is readable only "
            "while its payload lives as well, see AUTOBOT_EVENT_STREAM_DATA_TTL_SECONDS."
        ),
        component="events",
        range=(1, 31536000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVENT_STREAM_TASK_MAX_LENGTH",
        type=int,
        default=1000,
        description=("Approximate MAXLEN of each per-task Redis event stream (#23256)."),
        component="events",
        range=(1, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVENT_STREAM_DATA_TTL_SECONDS",
        type=int,
        default=604800,
        description=("Seconds an event payload hash and its id in the per-task deletion index live in Redis (#23255)."),
        component="events",
        range=(1, 31536000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVENT_STREAM_TASK_INDEX_LENGTH_FACTOR",
        type=int,
        default=10,
        description=(
            "Per-task deletion index keeps at most this multiple of the task stream's MAXLEN event ids (#23255)."
        ),
        component="events",
        range=(1, 1000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVENT_STREAM_MEMORY_MAX_EVENTS",
        type=int,
        default=10000,
        description=("Events the in-memory event stream retains before the oldest are evicted (#23256)."),
        component="events",
        range=(1, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVENT_STREAM_SUBSCRIBER_QUEUE_MAX",
        type=int,
        default=1000,
        description=(
            "Events buffered per in-memory event-stream subscriber before over-bound admission "
            "(with a warning) begins; events are never dropped below the hard ceiling (#23256)."
        ),
        component="events",
        range=(1, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVENT_STREAM_SUBSCRIBER_HARD_MAX",
        type=int,
        default=8000,
        description=(
            "Hard ceiling of an in-memory event-stream subscriber's queue (8x the bound by default); "
            "a subscription reaching it is ended with a counted metric, never silently thinned (#23256)."
        ),
        component="events",
        range=(1, 8000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_A2A_SSE_QUEUE_MAX",
        type=int,
        default=1000,
        description=(
            "Pub/sub messages buffered per A2A task SSE stream; artifacts block the reader, state "
            "changes drop oldest (#23256)."
        ),
        component="events",
        range=(1, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXEC_STREAM_CHUNK_QUEUE_MAX",
        type=int,
        default=1000,
        description=(
            "Output chunks buffered between a streamed command and its consumer; the producer blocks "
            "at the bound (#23256)."
        ),
        component="events",
        range=(1, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_COMPARE_QUEUE_MAX",
        type=int,
        default=1000,
        description=(
            "SSE events buffered between the model streams of a chat comparison and the response; "
            "the model streams block at the bound (#23256)."
        ),
        component="events",
        range=(1, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_SENTENCE_QUEUE_MAX",
        type=int,
        default=256,
        description=(
            "Sentences queued per voice WebSocket for speech synthesis; a sentence sent while the queue is "
            "full is rejected with a sentence_queue_full error, never waited for (#23256)."
        ),
        component="events",
        range=(1, 100000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TURN_WRITE_WAIT_SECONDS",
        type=float,
        default=90.0,
        description=(
            "How long a cancelled chat turn waits for a write that has begun (chat_workflow/turn_marks.py, "
            "#16805). Past it the write goes on by itself and the chat stays closed to new turns until it ends."
        ),
        component="events",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TURN_SLOT_WAIT_SECONDS",
        type=float,
        default=100.0,
        description=(
            "How long a new chat turn waits for an earlier one that may still be writing before it is refused "
            "(chat_workflow/thread_slot.py, #16805)."
        ),
        component="events",
    )
)
