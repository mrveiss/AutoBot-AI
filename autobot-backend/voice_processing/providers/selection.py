# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Active cloud ASR provider selection (Issue #10147).

The choice is kept in the settings file the backend and the Celery worker both read, under
``transcriber.asr_provider``. TRANSCRIBER_ASR_PROVIDER is only the default until a choice has been saved;
a saved "none" wins over it (#18233). It is read from disk on every call, so a change in one process holds
in every other at once; a file that cannot be read means nothing is chosen.
"""

import os
from typing import Any, Dict, List, Optional

from autobot_shared.logging_manager import get_logger
from voice_processing.providers.cloud.assemblyai_provider import AssemblyAIProvider
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
from voice_processing.providers.cloud.google_provider import GoogleSpeechProvider
from voice_processing.providers.lv.tilde_provider import TildeProvider
from voice_processing.saved_choice import SavedChoiceUnreadable, read_choice, write_choice

logger = get_logger(__name__)

_SETTING = "transcriber.asr_provider"
_NONE = "none"

#: External engines that are not cloud-credential providers but need the same choice (#18233).
_OTHER_EXTERNAL = ("tilde", "generic")

_PROVIDER_MAP = {
    "deepgram": DeepgramProvider,
    "assemblyai": AssemblyAIProvider,
    "google": GoogleSpeechProvider,
}


def _env_selected() -> Optional[str]:
    """Return the value of TRANSCRIBER_ASR_PROVIDER, lower-cased, or None."""
    raw = os.environ.get("TRANSCRIBER_ASR_PROVIDER", "").strip().lower()
    return raw or None


def _stored() -> Optional[str]:
    """The saved choice, ``"none"`` included; None when nothing was ever saved. BLOCKING file read.

    Read from disk, never from the process's cached copy: audio may leave only while the user's choice of
    that provider stands (#18233). A read that fails counts as ``"none"``.
    """
    try:
        return read_choice(_SETTING)
    except SavedChoiceUnreadable as exc:
        logger.error("The saved speech provider choice could not be read; treating it as none: %s", exc)
        return _NONE


def _store(value: str) -> None:
    """Save the choice where every process reads it. BLOCKING."""
    write_choice(_SETTING, value)


def get_active_asr_provider_id() -> Optional[str]:
    """The provider the user has chosen: the saved choice, else TRANSCRIBER_ASR_PROVIDER, else None."""
    saved = _stored()
    if saved:
        return None if saved == _NONE else saved
    return _env_selected()


def set_active_asr_provider(provider_id: Optional[str]) -> None:
    """Save the choice for every process; None saves "none", which the environment cannot override. BLOCKING."""
    valid = [*_PROVIDER_MAP, *_OTHER_EXTERNAL]
    if provider_id and provider_id not in valid:
        raise ValueError(f"Unknown provider: {provider_id!r}. Valid: {valid}")
    _store(provider_id or _NONE)
    logger.info("Active cloud ASR provider set to: %s", provider_id or "(none)")


def list_available_providers() -> List[Dict[str, Any]]:
    """Return metadata for every provider the settings screen offers, configured or not: the clouds and Tilde.

    Each entry: {id, name, configured, languages}
    """
    result = []
    for pid, cls in {**_PROVIDER_MAP, "tilde": TildeProvider}.items():
        instance = cls()
        result.append(
            {
                "id": pid,
                "name": instance.provider_name,
                "configured": instance.is_configured,
                "languages": instance.supported_languages,
            }
        )
    return result


def get_selected_cloud_provider() -> Optional[Any]:
    """Return an instance of the selected + configured cloud provider, or None."""
    pid = get_active_asr_provider_id()
    if pid is None:
        return None
    if pid in _OTHER_EXTERNAL:
        return None
    cls = _PROVIDER_MAP.get(pid)
    if cls is None:
        logger.warning("TRANSCRIBER_ASR_PROVIDER=%r is not a known provider id", pid)
        return None
    instance = cls()
    if not instance.is_configured:
        logger.warning("Selected cloud provider %r is not configured (missing API key)", pid)
        return None
    return instance
