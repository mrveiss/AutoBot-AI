# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Provider Registry Initialization

Register all speech providers on startup.
Part of Issue MVA-2185, Issue #10147.
"""

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from voice_processing.providers import AUTO_LANGUAGE, get_speech_provider_registry, read_once
from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.providers.lv.late_provider import LateProvider
from voice_processing.providers.lv.tilde_provider import TildeProvider
from voice_processing.providers.sphinx_provider import SphinxProvider
from voice_processing.providers.vosk_provider import VoskProvider
from voice_processing.providers.whisper_provider import WhisperProvider

logger = get_logger(__name__)

#: Above Generic (0), below every cloud provider (20) and LATE (10).
WHISPER_PRIORITY = 5
#: Latvian: below LATE and below a chosen Tilde, so it is the local engine used when neither can.
WHISPER_LATVIAN_PRIORITY = 3
#: The reserve local engines: below Whisper in every language, above Generic (#23689).
VOSK_PRIORITY = 2
SPHINX_PRIORITY = 1
#: Vosk for the user who set ``voice_interface.preferred_stt: vosk``: ahead of Whisper, still behind LATE.
VOSK_PREFERRED_PRIORITY = WHISPER_PRIORITY + 1
#: Above every local engine; in a chain only while selected.
CLOUD_PRIORITY = 20


def initialize_providers():
    """Register all speech providers.

    Priority system:
    - Higher priority = tried first
    - An external provider is used only while the user has chosen it (#18233)
    - LATE (priority 10) > Tilde (priority 5) for Latvian
    - Local pinned Whisper (priority 5) is the default for the Generic languages
    - Vosk (2) and Sphinx (1) are local reserves, registered when this host has them
    - Generic provider is fallback for all languages (priority 0)

    Cloud providers are credential-gated AT STARTUP: one is registered only when the vault holds its key then
    (#23409). A key stored on /secrets after startup is therefore not registered until the next restart. Registering
    every cloud provider and gating per call was not done on purpose: ``get_provider`` returns the first registered
    provider without an availability check, and the chain's "external fallthrough refused" reasons would change for
    unconfigured providers. Once registered, a rotation takes effect without a restart (the key is read per call).
    Never crashes startup — each cloud registration is wrapped in try/except.

    Idempotent per registry (#22302). Startup imports this module, whose import already calls it, and then
    calls it again. Registering twice listed every provider twice, so a provider that raised was retried
    as its own duplicate. The flag is set only after the last registration, so a call that raised part-way
    is not taken as complete, and what it had registered is removed again (#23504).
    """
    registry = get_speech_provider_registry()
    if registry.defaults_registered:
        return
    with registry.all_or_nothing():
        _register_cloud(registry)
        _register_latvian(registry)
        _register_local_and_generic(registry)
        _register_reserves(registry)
    registry.defaults_registered = True  # set only once every registration above completed
    logger.info("Speech providers initialized: cloud (if configured), LATE (lv), Tilde (lv), Generic (...)")


def _is_selected(provider_id: str):
    from voice_processing.providers.selection import get_active_asr_provider_id

    return lambda: read_once("asr", get_active_asr_provider_id) == provider_id


def _register_cloud(registry) -> None:
    # ── Cloud providers (Issue #10147) ────────────────────────────────────────
    # Import selection module to discover which provider (if any) is active.
    from voice_processing.providers.selection import _PROVIDER_MAP

    for provider_id, provider_cls in _PROVIDER_MAP.items():
        try:
            instance = provider_cls()
            if not instance.is_configured:
                logger.info(
                    "Cloud provider %r not configured (no API key) — skipping registration",
                    provider_id,
                )
                continue
            for lang in instance.supported_languages:
                registry.register(lang, instance, priority=CLOUD_PRIORITY)
            registry.declare_opt_in(instance, _is_selected(provider_id))
            logger.info(
                "Registered cloud provider %r for %d languages (priority=%d)",
                instance.provider_name,
                len(instance.supported_languages),
                CLOUD_PRIORITY,
            )
        except Exception as exc:
            logger.error("Failed to register cloud provider %r: %s", provider_id, exc)


def _register_latvian(registry) -> None:
    late = LateProvider()
    registry.register("lv", late, priority=10)  # Primary for Latvian
    registry.register("lat", late, priority=10)  # ISO 639-2 code

    tilde = TildeProvider()
    registry.register("lv", tilde, priority=5)  # Fallback for Latvian
    registry.register("lat", tilde, priority=5)
    # External: in a chain only while it is the chosen provider (#18233).
    registry.declare_opt_in(tilde, _is_selected("tilde"))


def _register_local_and_generic(registry) -> None:
    # ── Local pinned Whisper (Issue #17778) ───────────────────────────────────
    # The default transcriber when no cloud key is set. Priority 5 sits above
    # Generic (0) and below cloud (20). Latvian gets it below LATE and Tilde: no install
    # path provides LATE, and without a local fallback Latvian recordings failed (#18233).
    whisper = WhisperProvider(word_times=env("AUTOBOT_TRANSCRIBER_WORD_TIMES"))
    for lang in whisper.supported_languages:
        registry.register(lang, whisper, priority=WHISPER_PRIORITY)
    for lang in ("lv", "lat"):
        registry.register(lang, whisper, priority=WHISPER_LATVIAN_PRIORITY)
    # #22302: audio heard below the language-ID threshold goes to Whisper with no hint. Only a local model
    # takes it: no external provider is ever handed audio whose language nobody has decided. Generic cannot
    # take a no-hint transcription anyway. AUTO is routed only after Whisper itself identified the language,
    # so it is loaded. Its failing at transcribe time ends as TranscriptionUnavailableError, the same as any
    # local failure.
    registry.register(AUTO_LANGUAGE, whisper, priority=WHISPER_PRIORITY)

    # ── Generic fallback ──────────────────────────────────────────────────────
    generic = GenericProvider()
    registry.declare_opt_in(generic, _is_selected("generic"))  # recognize_google is external (#18233)
    for lang in generic.supported_languages:
        registry.register(lang, generic, priority=0)

    # Also register generic as lowest-priority fallback for Latvian
    registry.register("lv", generic, priority=-10)
    registry.register("lat", generic, priority=-10)


def _register_reserves(registry) -> None:
    """Vosk and Sphinx, each only when its package (and Vosk's model) is on this host (#23689)."""
    try:
        from config import get_config_section

        voice = get_config_section("voice_interface") or {}
        language = str(voice.get("stt_language") or "en").split("-")[0].lower()
        vosk = VoskProvider(voice.get("vosk_model_path"), language)
        if vosk.is_available():
            preferred = voice.get("preferred_stt") == "vosk"
            codes = ("lv", "lat") if language in ("lv", "lat") else (language,)
            for code in codes:
                registry.register(code, vosk, priority=VOSK_PREFERRED_PRIORITY if preferred else VOSK_PRIORITY)
        sphinx = SphinxProvider()
        if sphinx.is_available():
            for code in sphinx.supported_languages:
                registry.register(code, sphinx, priority=SPHINX_PRIORITY)
    except Exception as exc:
        logger.error("Failed to register the reserve speech providers: %s", exc)


# Auto-initialize on import
initialize_providers()
