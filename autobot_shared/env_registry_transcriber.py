# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Transcriber AUTOBOT_* environment variable registrations.

Split out of ``env_registry.py``, which sits at its grandfathered file-size ceiling (#14236); the transcriber
component arrived with the recording-progress route (#20910).
Imported by ``env_registry`` itself, so registration happens whenever it loads.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_DB_PATH",
        type=str,
        default="",
        description=(
            "SQLite database backing the transcriber, opened by both the backend and the Celery pipeline "
            "(transcriber/upload_security.py transcriber_db_path). Relative to the SSOT base_dir unless "
            "absolute; empty: transcriber.db in the transcriber data directory (#23454)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_PROGRESS_POLL_S",
        type=float,
        default=1.0,
        description="Seconds between status polls on the transcriber recording progress SSE stream.",
        component="voice",
        range=(0.1, 60.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_PROGRESS_MAX_S",
        type=float,
        default=3600.0,
        description="Maximum seconds a transcriber recording progress SSE stream stays open.",
        component="voice",
        range=(1.0, 86400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_LANGUAGE_ID_MIN_CONFIDENCE",
        type=float,
        default=0.5,
        description=(
            "Lowest probability at which the language Whisper hears in an upload's first 30 s is used to route "
            "it. Below it, a language token in the filename decides; with none, Whisper transcribes with no "
            "language hint and detects the language itself (voice_processing/language_detection.py, #22302)."
        ),
        component="voice",
        range=(0.0, 1.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_DEFAULT_LANGUAGE",
        type=str,
        default="en",
        description=(
            "Language an upload is transcribed in when its audio cannot be heard for language identification "
            "(Whisper not loadable, unreadable audio) and its filename names none (#22302)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_STORE_HOLD_WAIT_SECONDS",
        type=float,
        default=30.0,
        description=(
            "Seconds a process waits for a backend that is swapping the transcriber store before it gives up "
            "opening the database with an error (transcriber/store_startup.py hold_store_shared, #23538)."
        ),
        component="voice",
        range=(0.1, 3600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_STORE_HOLD_RETRY_SECONDS",
        type=float,
        default=0.1,
        description="Pause between non-blocking attempts at the shared hold on the transcriber store (#23538).",
        component="voice",
        range=(0.01, 10.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_WORD_TIMES",
        type=bool,
        default=True,
        description=("Ask the local engine for word times on recorded files (#23662)."),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_RECORDED_MODEL",
        type=str,
        default="",
        description=(
            "Speech model for recorded files, one of ssot_hf_models.RECORDED_SPEECH_MODELS; empty: the "
            "live-speech model. Live speech is not affected (#23664)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_RECORDED_MODEL_MIN_FREE_MB",
        type=int,
        default=0,
        description=(
            "Free memory required before loading the recorded-file model; 0: the model's own estimate " "(#23664)."
        ),
        component="voice",
        range=(0, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORD_SEGMENT_MAX_GAP_SECONDS",
        type=float,
        default=1.0,
        description=("A pause longer than this ends a segment built from word times (#23662)."),
        component="voice",
        range=(0.1, 60.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORD_SEGMENT_MAX_SECONDS",
        type=float,
        default=15.0,
        description=("Longest segment built from word times (#23662)."),
        component="voice",
        range=(1.0, 600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_BUDGET_BASE_SECONDS",
        type=float,
        default=600.0,
        description=("The fixed part of one inference's time budget; past it the engine counts as hung (#23121)."),
        component="voice",
        range=(0.01, 86400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_BUDGET_PER_AUDIO_SECOND",
        type=float,
        default=10.0,
        description=("Seconds added to the inference budget per second of audio, generous for a slow CPU (#23121)."),
        component="voice",
        range=(0.01, 86400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_BUDGET_UNKNOWN_SECONDS",
        type=float,
        default=14400.0,
        description=("The inference budget when neither length nor file size can be read (#23121)."),
        component="voice",
        range=(0.01, 86400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_BUDGET_MAX_SECONDS",
        type=float,
        default=172800.0,
        description=(
            "The longest budget any one inference gets, whatever length its file claims; raise it for very long "
            "recordings on a slow computer (#23121)."
        ),
        component="voice",
        range=(0.01, 2592000.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_CONTAINER_MIN_BITS_PER_SECOND",
        type=float,
        default=16000.0,
        description=(
            "Lowest bit rate a compressed file is assumed to have: its size over this is the audio length its "
            "inference budget is taken from (#23121)."
        ),
        component="voice",
        range=(500.0, 10000000.0),
    )
)
