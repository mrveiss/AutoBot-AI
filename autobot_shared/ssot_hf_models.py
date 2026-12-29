# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""HuggingFace models the backend loads at runtime and install must therefore pre-fetch (#19869, #19738).

The one place their ids are written. Each is read by the code that loads it and by
``autobot_shared.model_prefetch``, which install runs. Every id here MUST have an entry in
``pinned_model_registry`` (its revision and weight digests); a test pins that.

The Whisper size the speech model is, the sizes openai-whisper can load by name, and the one normalisation of a
configured size (``whisper_size``) live here too, so no caller restates them (#18477).
"""

from __future__ import annotations

from dataclasses import dataclass

#: Speech-to-text, loaded by ``autobot-backend/media/audio/pipeline.py``.
SPEECH_TO_TEXT_MODEL = "openai/whisper-base"

#: Models recorded-file transcription may be configured to use instead (#23664), each pinned in
#: ``pinned_model_registry``, with the free memory in MB asked of the host before loading it. The
#: figures are estimates, not measurements; AUTOBOT_TRANSCRIBER_RECORDED_MODEL_MIN_FREE_MB overrides.
RECORDED_SPEECH_MODELS: dict[str, int] = {
    "openai/whisper-small": 2500,
    "openai/whisper-large-v3-turbo": 7000,
}


@dataclass(frozen=True)
class LanguageSpeechModel:
    """The speech model of one language, and the free memory in MB asked for before loading it."""

    model_id: str
    min_free_gpu_mb: int
    min_free_host_mb: int


#: Languages (ISO 639-1) transcribed by a model of their own when it is installed and fits (#20110); the one place
#: that choice is made. Such a model is loaded only from the local cache, never downloaded on demand. Each id is
#: pinned in ``pinned_model_registry``. The memory figures are estimates, not measurements;
#: AUTOBOT_STT_LANGUAGE_MODEL_MIN_FREE_MB overrides them.
LANGUAGE_SPEECH_MODELS: dict[str, LanguageSpeechModel] = {
    "lv": LanguageSpeechModel("AiLab-IMCS-UL/whisper-large-v3-lv-late-cv19", 6000, 10000),
}
#: Other codes such a language arrives as (ISO 639-2).
_LANGUAGE_ALIASES: dict[str, str] = {"lat": "lv", "lav": "lv"}


def language_speech_model(language: str | None) -> LanguageSpeechModel | None:
    """The model of *language* (``lv``, ``lv-LV``, ``lat``), or None when it has none."""
    code = (language or "").strip().lower().split("-")[0]
    return LANGUAGE_SPEECH_MODELS.get(_LANGUAGE_ALIASES.get(code, code))


def language_codes(language: str) -> list[str]:
    """*language* and the other codes it arrives as."""
    return [language, *sorted(alias for alias, code in _LANGUAGE_ALIASES.items() if code == language)]


def is_language_speech_model(model_id: str) -> bool:
    return any(model.model_id == model_id for model in LANGUAGE_SPEECH_MODELS.values())


#: The Whisper size that model is (``openai/whisper-base`` -> ``base``): the default size every caller offers (#18477).
SPEECH_TO_TEXT_SIZE = SPEECH_TO_TEXT_MODEL.rsplit("whisper-", 1)[-1]
#: Every model name openai-whisper's ``load_model`` resolves by name (``whisper.available_models()``). A configured
#: size outside this set is refused: ``load_model`` would otherwise treat the string as a checkpoint path (#18477).
WHISPER_MODEL_SIZES: frozenset[str] = frozenset(
    {
        "tiny.en",
        "tiny",
        "base.en",
        "base",
        "small.en",
        "small",
        "medium.en",
        "medium",
        "large-v1",
        "large-v2",
        "large-v3",
        "large",
        "large-v3-turbo",
        "turbo",
    }
)
#: Code embeddings, loaded by ``autobot-backend/code_embedding_generator.py``.
CODE_EMBEDDING_MODEL = "microsoft/codebert-base"

#: The file, beside the settings files, that holds what speech recognition was chosen (#24187).
SPEECH_CHOICE_FILE = "speech_recognition.json"
#: Kept with the data: an earlier choice has been taken over, so a missing choice file means nothing is chosen.
SPEECH_TAKEN_OVER_FILE = "speech_recognition.taken_over"
#: The same record beside the choice file; either one is enough.
SPEECH_SAVED_FILE = "speech_recognition.saved"
#: Held by whoever writes or removes a speech model's files in the model cache (#24022).
SPEECH_MODEL_FILES_LOCK = ".autobot-files.lock"


def hub_repo_folder(model_id: str) -> str:
    """The model cache's folder name for *model_id*."""
    return "models--" + model_id.replace("/", "--")


#: What install fetches into the service user's cache, and checks is there afterwards. The speech model is among
#: them only where recognition on this host is chosen (#24187).
PREFETCHED_HF_MODELS: tuple[str, ...] = (SPEECH_TO_TEXT_MODEL, CODE_EMBEDDING_MODEL)


def whisper_size(value: object) -> str:
    """A configured Whisper size, stripped and lower-cased; unset or blank is ``SPEECH_TO_TEXT_SIZE`` (#18477).

    Raises ``ValueError`` for a name outside ``WHISPER_MODEL_SIZES``: CPU Whisper's ``load_model`` would read any
    other string as a checkpoint path to unpickle. The one normalisation every caller of a size uses.
    """
    size = str(value or "").strip().lower() or SPEECH_TO_TEXT_SIZE
    if size not in WHISPER_MODEL_SIZES:
        raise ValueError(f"Unknown whisper_model {size[:40]!r}; expected one of {sorted(WHISPER_MODEL_SIZES)}")
    return size
