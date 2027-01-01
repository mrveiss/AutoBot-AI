# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Which provider speaks for this installation (#23066), kept as the recognition choice is (#24187).

The choice is in its own file beside the settings files, which is its system of record: nothing copies it, only
this module writes it, and the general settings routes do not reach it. It is read from disk on every call, so a
change in one process holds in every other at once. Null means speech output is not configured, ``"local"`` the
speech worker on this server, ``"offline"`` the offline engine,
``"openai_compatible"`` the named speech server. A file that cannot be read, or a name that is no
provider's, means not configured.

Until a choice has been saved, AUTOBOT_SPEECH_OUTPUT_PROVIDER is the choice. The deployment writes it: ``local``
where a speech worker was deployed, empty where none was. An environment without the variable was written before it
existed; there a named speech worker (AUTOBOT_TTS_WORKER_HOST) keeps speaking, so an update silences nothing.

An external provider is chosen by a saved choice only: the environment cannot name one.
"""

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from integrations.capability_registry import TTS, get_capability_registry
from voice_processing.saved_choice import SavedChoiceUnreadable, read_choice_file, write_choice_file
from voice_processing.synthesis import (
    LOCAL_PROVIDER_ID,
    OFFLINE_PROVIDER_ID,
    OPENAI_COMPATIBLE_PROVIDER_ID,
    OWN_PROVIDER_IDS,
)

logger = get_logger(__name__)

#: The file, beside the settings files, that holds what speech output was chosen.
SPEECH_OUTPUT_CHOICE_FILE = "speech_output.json"
#: The key in that file.
_KEY = "tts_provider"
#: Every provider that may be chosen.
_PROVIDER_IDS = (LOCAL_PROVIDER_ID, OFFLINE_PROVIDER_ID, OPENAI_COMPATIBLE_PROVIDER_ID)
#: Read for AUTOBOT_SPEECH_OUTPUT_PROVIDER when the environment has no such variable; empty is an answer.
_NOT_WRITTEN = "not-written"


def _output_choice_path() -> Path:
    from config import config_manager

    return Path(config_manager.config_dir) / SPEECH_OUTPUT_CHOICE_FILE


def _environment_choice() -> Optional[str]:
    """The choice the environment makes while none was ever saved."""
    named = env("AUTOBOT_SPEECH_OUTPUT_PROVIDER", _NOT_WRITTEN).strip().lower()
    if named != _NOT_WRITTEN:
        if named and named not in OWN_PROVIDER_IDS:  # text leaves AutoBot only by an administrator's saved choice
            log_once(logger, logging.ERROR, f"env:{named}", "The environment cannot choose speech output %r", named)
            return None
        return named or None
    from autobot_shared.ssot_config import config

    vm = config.vm  # its host has a built-in default, so only one that was set counts
    return LOCAL_PROVIDER_ID if "tts" in vm.model_fields_set and vm.tts.strip() else None


def _saved_or_default() -> Optional[str]:
    """The saved choice; where none was ever saved, the environment's."""
    try:
        return read_choice_file(_output_choice_path(), _KEY)
    except FileNotFoundError:
        return _environment_choice()
    except (OSError, SavedChoiceUnreadable) as exc:
        log_once(logger, logging.ERROR, "unreadable", "The speech output choice cannot be read: %s", exc)
        return None


def speech_output_choice() -> Optional[str]:
    """What was chosen for speech output: None (not configured) or a provider id. BLOCKING."""
    chosen = _saved_or_default()
    if chosen is None or chosen in _PROVIDER_IDS:
        return chosen
    log_once(logger, logging.ERROR, f"unknown:{chosen}", "Speech output names no known provider (%r)", chosen)
    return None


def set_speech_output_choice(choice: Optional[str]) -> None:
    """Save *choice* for every process: None (not configured) or a provider id. BLOCKING."""
    if choice is not None and choice not in _PROVIDER_IDS:
        raise ValueError(f"Unknown provider: {choice!r}. Valid: {list(_PROVIDER_IDS)}")
    write_choice_file(_output_choice_path(), _KEY, choice)
    logger.info("Speech output choice set to: %s", choice or "(not configured)")


async def _state(provider: Any) -> Dict[str, Any]:
    """What the settings screen shows of one provider; never its key."""
    return {
        "id": provider.provider_id,
        "external": provider.is_external,
        "languages": list(await asyncio.to_thread(lambda: provider.supported_languages)),
        "installed": await asyncio.to_thread(provider.installed),
        "configured": await asyncio.to_thread(provider.configured),
    }


async def list_synthesis_providers() -> List[Dict[str, Any]]:
    """Every provider the settings screen offers."""
    return [await _state(p) for p in get_capability_registry().resolve(TTS)]
