# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Voice / speech-to-text AUTOBOT_* environment variable registrations.

Split out of ``env_registry.py`` (#22280) so that file stays under its size limit.
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

#: Default addresses of the cloud speech services, keyed by the variable that overrides each (#23921).
_SPEECH_SERVICE_DEFAULTS = {
    "AUTOBOT_ASSEMBLYAI_BASE_URL": "https://api.assemblyai.com/v2",
    "AUTOBOT_DEEPGRAM_LISTEN_URL": "https://api.deepgram.com/v1/listen",
}

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_MAX_TEXT_CHARS",
        type=int,
        default=2000,
        description=(
            "Longest text, in characters, that one request may have spoken; the routes and the voice connection "
            "refuse a longer one before any work, and the page cuts its own texts to fit (#24405)."
        ),
        component="voice",
        range=(1, 100000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SPEECH_OUTPUT_PROVIDER",
        type=str,
        default="",
        description=(
            "Who speaks while no speech-output choice has been saved on the SLM: empty is not configured, 'local' "
            "the speech worker, 'offline' the offline engine. The deployment writes it. Without the variable, a set "
            "AUTOBOT_TTS_WORKER_HOST counts as 'local'. A saved choice wins (#23066)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_BUILTIN_IDS_TTL_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds the ids of the speech service's built-in voices are kept for deciding which voice a "
            "non-administrator may name; a failed listing is not kept (#24385)."
        ),
        component="voice",
        range=(1, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_SILENCE_RMS_THRESHOLD",
        type=float,
        default=0.005,
        description=(
            "Audio RMS below which the waveform is treated as silence, so any STT "
            "transcript over it is a hallucination rather than a user turn (#13104)."
        ),
        component="voice",
        range=(0.0, 1.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_NO_SPEECH_PROB_THRESHOLD",
        type=float,
        default=0.8,
        description=(
            "Decoder no-speech probability at or above which an STT transcript is "
            "discarded as a silence hallucination (#13104)."
        ),
        component="voice",
        range=(0.0, 1.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VAD_SPEECH_THRESHOLD",
        type=float,
        default=0.5,
        description="Speech probability at or above which server-side speech detection calls audio speech (#16807).",
        component="voice",
        range=(0.0, 1.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VAD_MAX_SECONDS",
        type=float,
        default=600.0,
        description="Longest audio, in seconds, that server-side speech detection scans; longer is skipped (#16807).",
        component="voice",
        range=(1.0, 86400.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VAD_WAIT_SECONDS",
        type=float,
        # The transcript waits this long at most. The same 30 s the voice processor allows by default; no scan
        # has been timed yet.
        default=30.0,
        description="Longest a transcript waits for server-side speech detection, its queue included (#16807).",
        component="voice",
        range=(0.01, 3600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_EXTERNAL_TIMEOUT_SECONDS",
        type=float,
        # For short spoken input: 30 s without a byte from the service is an outage, not a slow answer.
        default=30.0,
        description=(
            "Seconds one network step (connect or read) of the external recogniser of the SpeechRecognition "
            "library may take before the request fails as an outage (#16807)."
        ),
        component="voice",
        range=(1.0, 600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MULTIMODAL_VOICE_CONFIDENCE_THRESHOLD",
        type=float,
        default=0.7,
        description=(
            "Fallback confidence threshold for VoiceProcessor when the multimodal.voice "
            "config section omits it (#13207)."
        ),
        component="voice",
        range=(0.0, 1.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MULTIMODAL_VOICE_PROCESSING_TIMEOUT",
        type=int,
        default=30,
        description=(
            "Fallback processing timeout in seconds for VoiceProcessor when the "
            "multimodal.voice config section omits it (#13207)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ASSEMBLYAI_BASE_URL",
        type=str,
        default=_SPEECH_SERVICE_DEFAULTS["AUTOBOT_ASSEMBLYAI_BASE_URL"],
        description=(
            "Base address of the AssemblyAI speech service, for example to use its EU region. "
            "HTTPS and public addresses only (voice_processing/providers/cloud, #23921)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DEEPGRAM_LISTEN_URL",
        type=str,
        default=_SPEECH_SERVICE_DEFAULTS["AUTOBOT_DEEPGRAM_LISTEN_URL"],
        description=(
            "Address of the Deepgram transcription endpoint, for example to use its EU region. "
            "HTTPS and public addresses only (voice_processing/providers/cloud, #23921)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_LANGUAGE_MODEL_MIN_FREE_MB",
        type=int,
        default=0,
        description=(
            "Free memory required before loading a language's own speech model (ssot_hf_models."
            "LANGUAGE_SPEECH_MODELS); 0: the model's own estimate. The model is used only when it is already in the "
            "model cache: fetch it with 'python -m autobot_shared.model_prefetch --language <code>' (#20110)."
        ),
        component="voice",
        range=(0, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_LANGUAGE_MODEL_LIVE_ON_CPU",
        type=bool,
        default=False,
        description=(
            "Whether live speech uses a language's own model on a host without a graphics card. Off: live speech "
            "keeps the usual model there, because one inference lock serves everybody and the latency is not "
            "measured. Recordings use the language's model either way (#20110)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_LOCAL_MODEL_LOAD_SECONDS",
        type=int,
        default=1800,
        description=(
            "How long loading a speech model from the local cache may take before it is given up on. A download "
            "is judged by AUTOBOT_WHISPER_LOAD_STALL_SECONDS instead (#20110)."
        ),
        component="voice",
        range=(0, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_LANGUAGE_MODEL_LIVE_WAIT_SECONDS",
        type=int,
        default=30,
        description=(
            "How long live speech waits for a language's own speech model while it loads, before the usual model "
            "transcribes that utterance. The load goes on. Recordings wait for the load (#20110)."
        ),
        component="voice",
        range=(0, 3600),
    )
)

#: Limits of one ffmpeg or ffprobe process over an uploaded file (#13615). 0 leaves a limit off.
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FFMPEG_CPU_SECONDS_BASE",
        type=int,
        default=600,
        description="CPU seconds allowed for any file, before the per-MiB share.",
        component="voice",
        range=(0, 2**50),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FFMPEG_CPU_SECONDS_PER_MB",
        type=int,
        default=60,
        description="CPU seconds added for each MiB of input, so length is not capped.",
        component="voice",
        range=(0, 2**50),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FFMPEG_MEMORY_MB",
        type=int,
        default=4096,
        description="Address space the process may map, in MiB.",
        component="voice",
        range=(0, 2**50),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FFMPEG_OUTPUT_BYTES_BASE",
        type=int,
        default=4 * 2**30,
        description="Bytes a written file may reach, before the per-input share.",
        component="voice",
        range=(0, 2**50),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FFMPEG_OUTPUT_PER_INPUT_BYTE",
        type=int,
        default=1000,
        description="Bytes of output added for each byte of input.",
        component="voice",
        range=(0, 2**50),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FFMPEG_NETWORK_ISOLATION",
        type=bool,
        default=True,
        description=(
            "Run ffmpeg in a network namespace of its own, where the host lets an unprivileged process make one "
            "(#13615). Elsewhere it keeps the network and only its protocol list restricts it."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_GPU_COOL_DOWN_SECONDS",
        type=int,
        default=300,
        description="Seconds speech recognition stays off a graphics card that failed, before trying again (#20095).",
        component="voice",
        range=(1, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="TTS_FORCE_CPU",
        type=bool,
        default=False,
        description=(
            "Speech worker: keep the model off the graphics card even where torch is a CUDA build. The tts-worker "
            "role sets it when tts_has_gpu is false (#13766)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_MODEL_DOWNLOAD_STALL_SECONDS",
        type=int,
        default=60,
        description=(
            "How long a speech model download a person started may receive nothing before it is given up "
            "on. What was received is kept, and the download continues from there (#24022)."
        ),
        component="voice",
        range=(5, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STT_MODEL_IN_USE_TTL_SECONDS",
        type=int,
        default=60,
        description=(
            "How long a language's speech model still counts as in use after its last load or transcription. "
            "The mark lapses by itself after a crash (#24022)."
        ),
        component="voice",
        range=(10, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_TURN_LANGUAGE_MIN_SECONDS",
        type=float,
        default=1.5,
        description=(
            "Shortest recording, silence included, whose identified language is taken for a voice turn; a shorter "
            "one keeps the last turn's language. Not measured (#20113)."
        ),
        component="voice",
        range=(0.0, 30.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_TURN_LANGUAGE_MIN_CONFIDENCE",
        type=float,
        default=0.5,
        description=(
            "Lowest probability at which an identified language is taken for a voice turn; below it the last "
            "turn's language is kept. Not measured (#20113)."
        ),
        component="voice",
        range=(0.0, 1.0),
    )
)

#: The speaking rates anything may ask a speech provider for, as factors of the voice's own speed (#23136). The speech
#: worker's node has no ``autobot_shared``: its module and role defaults repeat it, and a test holds them equal.
SPEAKING_RATE_RANGE = (0.5, 2.0)

register_env_var(
    EnvVarSpec(
        name="TTS_RATE_MIN",
        type=float,
        default=SPEAKING_RATE_RANGE[0],
        description=(
            "Speech worker: slowest speaking rate a request may ask for, as a factor of the voice's own speed "
            "(#23136)."
        ),
        component="voice",
        range=SPEAKING_RATE_RANGE,
    )
)

register_env_var(
    EnvVarSpec(
        name="TTS_RATE_MAX",
        type=float,
        default=SPEAKING_RATE_RANGE[1],
        description=(
            "Speech worker: fastest speaking rate a request may ask for, as a factor of the voice's own speed "
            "(#23136)."
        ),
        component="voice",
        range=SPEAKING_RATE_RANGE,
    )
)

register_env_var(
    EnvVarSpec(
        name="TTS_WARM_VOICES",
        type=int,
        default=4,
        description=(
            "Speech worker: how many lately used voices, besides the default one, are remembered and warmed after "
            "a restart; 0 remembers none (#21365)."
        ),
        component="voice",
        range=(0, 64),
    )
)

register_env_var(
    EnvVarSpec(
        name="TTS_WARM_VOICES_MAX_AGE_DAYS",
        type=int,
        default=30,
        description="Speech worker: days without use after which a voice is no longer warmed after a restart (#21365).",
        component="voice",
        range=(1, 3650),
    )
)
