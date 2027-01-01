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
        name="TRANSCRIBER_ENABLED",
        type=bool,
        default=True,
        description=(
            "Whether the backend opens the transcriber store at startup. Off: the store is not opened, moved or "
            "proposed for relocation. Read in one place, transcriber/store_startup.py."
        ),
        component="voice",
    )
)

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
        name="AUTOBOT_TRANSCRIBER_LEFTOVER_MIN_AGE_SECONDS",
        type=float,
        default=86400.0,
        description=(
            "Seconds an audio file that no recording names must be unchanged before it is listed for removal, and "
            "again before an approved removal takes it (transcriber/leftover_audio_proposal.py, #23906)."
        ),
        component="voice",
        range=(0.0, 31536000.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_SEPARATION_MEMORY_SHARE",
        type=float,
        default=0.8,
        description=(
            "Share of the available host memory speaker separation may take for clustering. A recording that "
            "needs more is separated in windows (#23944); when a window needs more too, it is transcribed "
            "without speakers (media/audio/separation_memory.py, #23731)."
        ),
        component="voice",
        range=(0.1, 1.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_SEPARATION_WINDOW_SECONDS",
        type=float,
        default=1800.0,
        description=(
            "Length of the windows used when a whole recording cannot be separated in one run for lack of memory. "
            "Their speakers are matched by voice; memory grows with the square of the window "
            "(media/audio/speaker_windows.py, #23944). A recording that fits is not cut, however long."
        ),
        component="voice",
        range=(600.0, 14400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_SEPARATION_OVERLAP_SECONDS",
        type=float,
        default=120.0,
        description="Seconds neighbouring speaker-separation windows share; each answers for half of it (#23944).",
        component="voice",
        range=(10.0, 240.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_SEPARATION_LINK_DISTANCE",
        type=float,
        default=0.35,
        description=(
            "Largest cosine distance between two voice embeddings from different windows for them to count as one "
            "person. Higher joins more; a number of speakers the user gave goes before it. The default is a guess "
            "that has not been measured on any recording (#23944)."
        ),
        component="voice",
        range=(0.0, 2.0),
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
        name="AUTOBOT_TRANSCRIBER_SEGMENTATION",
        type=str,
        default="per_turn",
        description=(
            "How a recording with separated speakers is transcribed: per_turn (each speaker turn on its own) "
            "or whole_file (the whole file once, cut at speaker changes where word times exist) (#23662)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS",
        type=float,
        default=1.0,
        description=("Neighbouring turns of one speaker closer than this are transcribed as one (#23662)."),
        component="voice",
        range=(0.0, 30.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS",
        type=float,
        default=30.0,
        description=(
            "Joining turns never makes a block longer than this (#23662). A longer turn is transcribed in pieces "
            "of at most about this length, cut at quiet points (#23731), and so is a recording without speaker "
            "turns. Where languages are judged, a stretch is never longer than the model's 30 s window (#23663)."
        ),
        component="voice",
        range=(5.0, 600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_OVERLAP_MIN_SECONDS",
        type=float,
        default=0.25,
        description=("Seconds of simultaneous speech from which a segment is marked as overlapping (#23662)."),
        component="voice",
        range=(0.0, 30.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_SHORT_TURN_SECONDS",
        type=float,
        default=2.0,
        description=(
            "A speaker turn shorter than this never decides a language: it takes the speaker's from longer "
            "turns, else the recording's (#23663)."
        ),
        component="voice",
        range=(0.0, 30.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_TURN_LANGUAGES",
        type=str,
        default="",
        description=(
            "Comma-separated language codes a speaker turn may be decided as; empty: any language the model "
            "knows (#23663)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_TURN_LANGUAGE_TRIES",
        type=int,
        default=2,
        description=(
            "How many likely languages are transcribed and compared when a turn's language is doubtful " "(#23663)."
        ),
        component="voice",
        range=(1, 5),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_HEARTBEAT_SECONDS",
        type=float,
        default=30.0,
        description=("How often a running transcription says it is alive (#23666)."),
        component="voice",
        range=(1.0, 3600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_STALE_AFTER_SECONDS",
        type=float,
        default=900.0,
        description=("A processing recording silent for this long counts as abandoned and may be run again (#23666)."),
        component="voice",
        range=(60.0, 86400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_PENDING_STUCK_SECONDS",
        type=float,
        default=900.0,
        description=("A queued recording not picked up after this long may be queued again (#23666)."),
        component="voice",
        range=(1.0, 86400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_MEDIA_TICKET_SECONDS",
        type=int,
        default=300,
        description=("How long one playback ticket lasts; the player renews it halfway (#23668)."),
        component="voice",
        range=(30, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_MEDIA_RANGE_MAX_BYTES",
        type=int,
        default=4194304,
        description=("Most bytes one ranged media request returns; a player asks for the rest (#23668)."),
        component="voice",
        range=(65536, 67108864),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_NAME_MIN_CONFIDENCE",
        type=float,
        default=0.5,
        description=("Lowest share of the evidence at which a speaker-name suggestion is offered (#23672)."),
        component="voice",
        range=(0.0, 1.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_NAME_TAIL_WORDS",
        type=int,
        default=10,
        description=("How many words at the end of a turn are searched for the name of the next speaker (#23672)."),
        component="voice",
        range=(1, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIPT_PART_CHARS",
        type=int,
        default=30000,
        description=(
            "Characters of transcript sent to the model in one call. A longer transcript is analysed in parts "
            "of this size and the results are then combined (#23676)."
        ),
        component="voice",
        range=(2000, 1_000_000),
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
            "Speech model for recorded files (transcriber runs, knowledge audio, long uploads), one of "
            "ssot_hf_models.RECORDED_SPEECH_MODELS; empty: the live-speech model. Live speech is not affected (#23664)."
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
        name="AUTOBOT_TRANSCRIBER_VIDEO_PROBE_SECONDS",
        type=float,
        default=10.0,
        description="Longest a request waits to learn whether a recording has a picture (#23668).",
        component="transcriber",
        range=(0.1, 120.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRANSCRIBER_KB_CLAIM_SECONDS",
        type=float,
        default=300.0,
        description=(
            "Seconds after which a claim to add a recording to the knowledge base counts as left by a dead "
            "process and may be taken over. A running add refreshes its claim every third of this (#23731)."
        ),
        component="voice",
        range=(30.0, 86400.0),
    )
)
