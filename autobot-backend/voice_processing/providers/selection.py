# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Active cloud ASR provider selection (Issue #10147).

The choice is kept in its own file beside the settings files, which the backend and the Celery worker both
read, and only this module writes it: the general settings routes do not reach it (#24187). Nothing saved or
"unconfigured" means speech recognition is not configured, "none" means the engines on this server, and anything
else names one external provider. TRANSCRIBER_ASR_PROVIDER is only the default until a choice has been saved; a
saved value wins over it (#18233). It is read from disk on every call, so a change in one process holds in every
other at once; a file that cannot be read means not configured.
"""

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from autobot_shared.logging_manager import get_logger
from voice_processing.providers.cloud.assemblyai_provider import AssemblyAIProvider
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
from voice_processing.providers.cloud.google_provider import GoogleSpeechProvider
from voice_processing.providers.lv.tilde_provider import TildeProvider
from voice_processing.saved_choice import (
    SavedChoiceUnreadable,
    read_choice,
    read_choice_file,
    read_flag_file,
    write_choice_file,
)

logger = get_logger(__name__)

#: The one place the choice is read from. ``asr_provider`` in it is null while nothing was ever chosen.
_CHOICE_FILE = "speech_recognition.json"
#: The key in that file.
_KEY = "asr_provider"
#: Beside it: whether the administrator allowed the browser's own recogniser (#24219). Absent means not allowed.
_BROWSER_KEY = "browser_recogniser_allowed"
#: Where the choice was kept before: a value in the general settings, read once to take it over.
_EARLIER_SETTING = "transcriber.asr_provider"
#: Kept with the data, not the settings: the earlier choice has been taken over, which happens once.
_TAKEN_OVER_FILE = "speech_recognition.taken_over"
_NONE = "none"
_UNSET = "unconfigured"
_UNREADABLE = "unreadable"
#: The choice that means the engines on this server; anything else but None names an external provider.
LOCAL = "local"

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


def _choice_path() -> Path:
    from config import config_manager

    return Path(config_manager.config_dir) / _CHOICE_FILE


def _record_path() -> Path:
    from autobot_shared.ssot_config import config

    return config.path.data_path / _TAKEN_OVER_FILE


def _beside_path() -> Path:
    """The second record, beside the choice file: written wherever the choice itself could be."""
    return _choice_path().with_name("speech_recognition.saved")


def _record_take_over() -> None:
    """Called once the choice file is written. Either record is enough to keep an earlier value from returning.

    A record that cannot be written is logged: the choice applies.
    """
    for locate in (_beside_path, _record_path):
        try:
            record = locate()
            if not record.exists():
                record.parent.mkdir(parents=True, exist_ok=True)
                write_atomically(record, "taken over\n")
        except OSError as exc:
            logger.error(
                "A take-over record could not be written; the saved choice applies and the next start writes it: %s",
                exc,
            )


#: Set when an earlier choice could not be taken over: nothing is chosen until a start-up or a save succeeds.
_take_over_failed = False


def take_over_earlier_choice() -> None:
    """Once per installation: move a choice saved in the general settings into the choice file. BLOCKING.

    A choice written there by hand counts. That this has happened is recorded beside the choice file and beside
    the data, so a choice file that goes missing later reads as not configured. A settings file that cannot be
    read records nothing, and the next start tries again. The general settings are left as they are.
    """
    global _take_over_failed
    path = _choice_path()
    earlier = None
    try:
        with exclusive_file_lock(path):  # every process starting at once waits here
            if not path.exists():
                if _beside_path().exists() or _record_path().exists():
                    return
                earlier = read_choice(_EARLIER_SETTING) or None  # an empty value chose nothing
                write_choice_file(path, _KEY, earlier)
            _record_take_over()  # after the choice file: stopping in between loses nothing
    except (OSError, SavedChoiceUnreadable) as exc:
        if not _take_over_failed:  # every read tries again until it works; it is said once per process
            logger.error("An earlier speech choice was not written to the choice file; nothing is chosen: %s", exc)
        _take_over_failed = True
        return
    _take_over_failed = False
    if earlier is not None:
        logger.warning(
            "Speech provider choice %r was taken over from the general settings. It is now changed on the SLM "
            "page only; transcriber.asr_provider in the settings files is no longer read",
            earlier,
        )


def _stored() -> Optional[str]:
    """The saved choice, ``"none"`` included; None when nothing was ever saved. BLOCKING file read.

    Read from disk, never from the process's cached copy: audio may leave only while the user's choice of
    that provider stands (#18233). A file that is missing or cannot be read chooses nothing.
    """
    try:
        path = _choice_path()
        if not path.exists():  # a process that reads before registering the providers
            take_over_earlier_choice()
        return read_choice_file(path, _KEY)
    except FileNotFoundError:
        return _UNREADABLE if _take_over_failed else _UNSET
    except (OSError, SavedChoiceUnreadable) as exc:
        logger.error("The saved speech provider choice could not be read; treating it as not configured: %s", exc)
        return _UNREADABLE


def browser_recogniser_allowed() -> bool:
    """Whether the administrator allowed the browser's own recogniser, which may send audio outside. BLOCKING."""
    return read_flag_file(_choice_path(), _BROWSER_KEY)


def _store(value: str, allow_browser: Optional[bool] = None) -> None:
    """Save *value* as the choice, for every process at once; *allow_browser* None keeps that answer. BLOCKING."""
    path = _choice_path()
    with exclusive_file_lock(path):
        allowed = browser_recogniser_allowed() if allow_browser is None else allow_browser
        write_choice_file(path, _KEY, value, {_BROWSER_KEY: allowed})
        _record_take_over()  # a saved choice is never replaced by an earlier one


def get_active_asr_provider_id() -> Optional[str]:
    """The external provider the user has chosen, or None. BLOCKING."""
    choice = recognition_choice()
    return None if choice == LOCAL else choice


def recognition_choice() -> Optional[str]:
    """What was chosen for speech recognition: None (not configured), ``LOCAL`` or a provider id. BLOCKING.

    The saved choice, else TRANSCRIBER_ASR_PROVIDER. A name that is no provider's chooses nothing.
    """
    saved = _stored()
    chosen = saved or _env_selected()
    if chosen in (_NONE, LOCAL):
        return LOCAL
    if chosen in (None, _UNSET, _UNREADABLE):
        return None
    if chosen not in (*_PROVIDER_MAP, *_OTHER_EXTERNAL):
        logger.error("Speech recognition names no known provider (%r); treating it as not configured", chosen)
        return None
    return chosen


def set_recognition_choice(choice: Optional[str], allow_browser: Optional[bool] = None) -> None:
    """Save *choice* for every process: None (not configured), ``LOCAL`` or a provider id. BLOCKING."""
    if choice is None:
        _store(_UNSET, allow_browser)
        logger.info("Speech recognition is now not configured")
        return
    set_active_asr_provider(None if choice == LOCAL else choice, allow_browser)


def set_active_asr_provider(provider_id: Optional[str], allow_browser: Optional[bool] = None) -> None:
    """Save the choice for every process; None saves "none", which the environment cannot override. BLOCKING."""
    valid = [*_PROVIDER_MAP, *_OTHER_EXTERNAL]
    if provider_id is not None and provider_id not in valid:
        raise ValueError(f"Unknown provider: {provider_id!r}. Valid: {valid}")
    _store(provider_id or _NONE, allow_browser)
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
