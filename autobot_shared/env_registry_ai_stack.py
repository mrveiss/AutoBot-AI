# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* variables for the AI Stack client timeouts (#22141)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AI_STACK_REQUEST_TIMEOUT_SECONDS",
        type=int,
        default=60,
        description="Total timeout, in seconds, for one AI Stack request (services/ai_stack_client.py).",
        component="ai_stack",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AI_STACK_RETRY_INTERVAL_SECONDS",
        type=int,
        default=60,
        description="Seconds between AI Stack reconnect probes while the stack is unreachable.",
        component="ai_stack",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AI_STACK_OLLAMA_TAGS_TIMEOUT_SECONDS",
        type=int,
        default=10,
        description="Timeout, in seconds, for the Ollama model listing the AI Stack client uses to list agents.",
        component="ai_stack",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DISABLE_EXTERNAL_APIS",
        type=bool,
        default=False,
        description=(
            "Privacy-first switch (#19822). On: the guarded egress path refuses any public (external) "
            "address; AutoBot-internal, private-network and local-model (Ollama) targets stay allowed "
            "(http_egress_guard.py). Replaces the unread DISABLE_EXTERNAL_APIS."
        ),
        component="ai_stack",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_AUDIO_CHUNK_SECONDS",
        type=float,
        default=30.0,
        description=(
            "Longest piece of a recording transcribed in one inference; the speech model is "
            "free for other callers between pieces (media/audio/chunked_transcription.py, #23678)."
        ),
        component="voice",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS",
        type=float,
        default=5.0,
        description=(
            "How far back from a piece boundary knowledge ingest looks for the quietest point to cut at, so "
            "words are not split (media/audio/chunked_transcription.py, #23678). A long speaker turn of the "
            "transcriber is cut the same way (#23731)."
        ),
        component="voice",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_LOAD_STALL_SECONDS",
        type=float,
        default=900.0,
        description=(
            "Longest a speech model load may go without the model's repository folder changing, for knowledge ingest "
            "and the transcriber alike. A download that keeps arriving has no time limit. Bytes held only in the "
            "shared transfer cache are not seen, and reading a downloaded model into memory changes nothing, so "
            "keep this above both times (#23783)."
        ),
        component="voice",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_AUDIO_MODEL_LOAD_SECONDS",
        type=str,
        default="",
        description=(
            "No longer read; setting it logs a warning at startup. AUTOBOT_WHISPER_LOAD_STALL_SECONDS replaces it "
            "with a different meaning (#23783)."
        ),
        component="voice",
        deprecated_since="#23783",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MEDIA_WORK_DIR",
        type=str,
        default="",
        description=(
            "Directory audio and video are downloaded and decoded into, on a disk with room for hours of 16 kHz "
            "audio; empty: media-work under the data directory, and the system temporary directory only when "
            "that cannot be created (media/audio/work_dir.py, #23731)."
        ),
        component="voice",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_QUEUE_CHECK_SECONDS",
        type=float,
        default=3.0,
        description=(
            "Longest a link to the knowledge base waits for the task broker before it is served in the request "
            "instead (transcriber/handover.py, #23731)."
        ),
        component="voice",
        range=(0.1, 60.0),
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_AUDIO_LOCK_WAIT_SECONDS",
        type=float,
        default=900.0,
        description=(
            "Longest one piece waits for the shared speech model before knowledge ingest gives up; this "
            "wait does not count towards the time allowed for the piece itself (#23678)."
        ),
        component="voice",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PLAYBACK_WAIT_SECONDS",
        type=float,
        default=60.0,
        description=(
            "Longest server-side playback waits for audio that is already playing before it reports busy "
            "(media/audio/playback.py, #23678). Read once at import."
        ),
        component="voice",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OFFLINE_SPEECH_WAIT_SECONDS",
        type=float,
        default=60.0,
        description=(
            "Longest a caller waits for the offline speech engine while another call holds it, so a hung "
            "driver cannot pile up worker threads (services/offline_speech.py, #23678)."
        ),
        component="voice",
    )
)
