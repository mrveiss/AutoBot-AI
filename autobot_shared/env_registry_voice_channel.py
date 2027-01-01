# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_VOICE_INGEST_* registrations: the live audio channel of a voice conversation (#22986).

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

#: Limits of the live audio channel (#22986). Audio is 16 kHz mono 16-bit PCM.
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_MIN_SPEECH_MS",
        type=int,
        default=150,
        description=(
            "Speech, in ms, an utterance of the live audio channel needs; one with less is called off (#22986)."
        ),
        component="voice",
        range=(0, 5000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_PRE_ROLL_MS",
        type=int,
        default=300,
        description="Audio, in ms, kept from before speech starts, so that its first sound is heard (#22986).",
        component="voice",
        range=(0, 2000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_MAX_UTTERANCE_SECONDS",
        type=int,
        default=60,
        description=(
            "Longest utterance of the live audio channel; longer speech is cut here and goes on as the next one "
            "(#22986)."
        ),
        component="voice",
        range=(5, 600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_DETECT_THREADS",
        type=int,
        default=2,
        description=(
            "Threads per worker process that find speech in live audio, apart from the scan of recordings " "(#22986)."
        ),
        component="voice",
        range=(1, 32),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_MAX_FRAME_BYTES",
        type=int,
        default=32000,
        description=("Largest binary message of the live audio channel; 32000 is one second (#22986)."),
        component="voice",
        range=(320, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_MAX_CONTROL_CHARS",
        type=int,
        default=4096,
        description=("Longest text message the live audio channel reads (#22986)."),
        component="voice",
        range=(256, 65536),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_RATE_FACTOR",
        type=float,
        default=1.25,
        description=("How many times faster than real time live audio may arrive, once the burst is used (#22986)."),
        component="voice",
        range=(1.0, 100.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_BURST_SECONDS",
        type=float,
        default=5.0,
        description=("Seconds of live audio a session may send at once, ahead of the rate (#22986)."),
        component="voice",
        range=(1.0, 600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_PENDING_UTTERANCES",
        type=int,
        default=3,
        description=("Utterances of one session that may wait for recognition; the next is refused (#22986)."),
        component="voice",
        range=(1, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_MAX_SESSION_SECONDS",
        type=int,
        default=1800,
        description=("Longest live audio session; the page opens another if it still listens (#22986)."),
        component="voice",
        range=(10, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_IDLE_SECONDS",
        type=int,
        default=60,
        description=("A live audio session that receives nothing for this long is closed (#22986)."),
        component="voice",
        range=(5, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_SESSIONS_PER_USER",
        type=int,
        default=2,
        description=("Live audio sessions one user may have open, across all worker processes (#22986)."),
        component="voice",
        range=(1, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_SESSIONS_PER_WORKER",
        type=int,
        default=8,
        description=("Live audio sessions one worker process serves at once (#22986)."),
        component="voice",
        range=(1, 10000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_HEARTBEAT_SECONDS",
        type=int,
        default=10,
        description=(
            "How often a live audio session renews its slot and checks the sign-in again; never less often than "
            "three times in the slot's lifetime (#22986)."
        ),
        component="voice",
        range=(1, 300),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_SLOT_TTL_SECONDS",
        type=int,
        default=30,
        description=("How long a live session's slot lasts unrenewed, after a worker dies (#22986)."),
        component="voice",
        range=(5, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_PARTIAL_INTERVAL_MS",
        type=int,
        default=1500,
        description=(
            "Speech, in ms, between two partial transcripts of one live utterance, made by this server's recogniser "
            "only; each one recognises the utterance from its start again. 0 sends none (#22986)."
        ),
        component="voice",
        range=(0, 60000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_MESSAGES_PER_SECOND",
        type=int,
        default=50,
        description=("Messages of any kind a live audio session may send each second, after a burst (#22986)."),
        component="voice",
        range=(1, 10000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_INGEST_RECOGNITIONS_PER_WORKER",
        type=int,
        default=9,
        description=("Live recognitions one worker process runs at once, ended sessions' included (#22986)."),
        component="voice",
        range=(1, 10000),
    )
)
