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
        default="data/transcriber.db",
        description=(
            "SQLite database backing the transcriber. Relative to the working "
            "directory unless given as an absolute path."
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
