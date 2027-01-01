# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The OpenAI-compatible speech server that speaks, as an administrator names it on the SLM (#23066).

Its address, model id, voices, default voice and languages: nothing is built in, and all blank means none is set
up. It is a file of its own that only this module writes, apart from the server that recognises speech, as they may
be different machines. Which addresses are allowed is ``speech_server.py``'s, for both.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple, Optional

from voice_processing import speech_server
from voice_processing.providers.unnamed_language import hint_code

_FILE = "speech_output_server.json"
MAX_NAMES = 200
MAX_NAME_LENGTH = speech_server.MAX_MODEL_ID_LENGTH


class SpeechOutputServer(NamedTuple):
    base_url: str
    model_id: str
    voices: tuple[str, ...]
    default_voice: str
    languages: tuple[str, ...]


def _path() -> Path:
    from config import config_manager

    return Path(config_manager.config_dir) / _FILE


def _names(values: Sequence[str]) -> tuple[str, ...]:
    """*values* trimmed, without blanks or repeats."""
    names = tuple(dict.fromkeys(value.strip() for value in values if value.strip()))
    if len(names) > MAX_NAMES or any(len(name) > MAX_NAME_LENGTH for name in names):
        raise ValueError("Too many or too long names")
    return names


def _codes(values: Sequence[str]) -> tuple[str, ...]:
    """*values* as short language codes; ``ValueError`` for one that is none."""
    codes = tuple(hint_code(value) for value in _names(values))
    if "" in codes:
        raise ValueError("A language is given by its short code")
    return tuple(dict.fromkeys(codes))


def clean_output_server(
    base_url: str, model_id: str, voices: Sequence[str], default_voice: str, languages: Sequence[str]
) -> Optional[SpeechOutputServer]:
    """The server as it is saved; None when everything is blank. ``ValueError`` for anything else that is not one."""
    address, model, voice = base_url.strip(), model_id.strip(), default_voice.strip()
    offered, spoken = _names(voices), _codes(languages)
    if not (address or model or voice or offered or spoken):
        return None
    if not model or len(model) > MAX_NAME_LENGTH or not spoken or voice not in offered:
        raise ValueError("A speech server needs an address, a model id, its voices, one of them and its languages")
    return SpeechOutputServer(speech_server.clean_address(address), model, offered, voice, spoken)


def _parsed(saved: dict) -> Optional[SpeechOutputServer]:
    for field in ("voices", "languages"):  # a string here would be read letter by letter
        if not isinstance(saved[field], list) or not all(isinstance(name, str) for name in saved[field]):
            raise ValueError("not a list of names")
    return clean_output_server(*(saved[field] for field in SpeechOutputServer._fields))


def read_output_server() -> Optional[SpeechOutputServer]:
    """The saved server, None when there is none or the file cannot be read. BLOCKING file read."""
    return speech_server.read_saved(_path(), _parsed)


def save_output_server(server: Optional[SpeechOutputServer]) -> None:
    """Replace the saved server; None clears it. BLOCKING."""
    blank = SpeechOutputServer("", "", (), "", ())
    speech_server.write_saved(_path(), (server or blank)._asdict())
