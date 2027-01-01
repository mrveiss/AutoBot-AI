# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
How a voice provider choice is saved and read (#18233, #23708, #24187).

The backend workers and the Celery worker read the same files, and they are read from disk on every call, so a
choice saved by one process holds in every other at once and survives a restart. What an unreadable file
means is the caller's to say, and it must never mean "some other provider".

A choice is kept in one of two places. ``read_choice``/``write_choice``: a value in the shared settings files,
which the general settings routes write too. ``read_choice_file``/``write_choice_file``: a file of its own, for a
choice those routes must not reach; only the module that owns the choice writes it.
"""

import json
from pathlib import Path
from typing import Optional

import yaml

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from services.config_write_lock import locked_config_write


class SavedChoiceUnreadable(Exception):
    """The file that holds a choice could not be read, so what was chosen is unknown."""


def _value_in(path: Path, setting: str) -> Optional[str]:
    """The value of *setting* ("section.key") in *path*, None when it holds none. Raises when it cannot be read."""
    try:
        with open(path, encoding="utf-8") as handle:
            # json for settings.json: YAML refuses some characters JSON writes raw (U+007F, C1)
            data = json.load(handle) if path.suffix == ".json" else yaml.safe_load(handle)
    except FileNotFoundError:
        return None
    section, key = setting.split(".", 1)
    value = ((data or {}).get(section) or {}).get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{setting} is not text")
    return value


def read_choice(setting: str) -> Optional[str]:
    """The saved value of *setting*, an empty one included; None when nothing was ever saved. BLOCKING file read."""
    from config import config_manager

    try:
        saved = _value_in(config_manager.settings_file, setting)
        return saved if saved is not None else _value_in(config_manager.base_config_file, setting)
    except (OSError, ValueError, AttributeError, yaml.YAMLError) as exc:
        raise SavedChoiceUnreadable(str(exc)) from exc


@locked_config_write
def write_choice(setting: str, value: str) -> None:
    """Set and save as one step: no other thread's reload can land between them and restore the old choice."""
    from config import config_manager

    with config_manager.settings_write():
        config_manager.set_nested(setting, value)
        config_manager.save_settings()


def read_choice_file(path: Path, key: str) -> Optional[str]:
    """The value of *key* in the choice file *path*, None when null: nothing was chosen. BLOCKING file read.

    Raises FileNotFoundError when there is no file, and SavedChoiceUnreadable when it cannot be read or holds
    neither null nor a name.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)[key]
        if value is not None and not (isinstance(value, str) and value.strip()):
            raise ValueError(f"{key} is neither null nor a name")
    except FileNotFoundError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SavedChoiceUnreadable(str(exc)) from exc
    return value


def write_choice_file(path: Path, key: str, value: Optional[str], flags: Optional[dict[str, bool]] = None) -> None:
    """Replace the choice file in one step, one writer at a time across processes. BLOCKING."""
    with exclusive_file_lock(path):
        write_atomically(path, json.dumps({key: value, **(flags or {})}) + "\n")


def read_flag_file(path: Path, key: str) -> bool:
    """Whether *key* is ``true`` in the choice file *path*; anything else, an unreadable file too, is no. BLOCKING."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle).get(key) is True
    except (OSError, ValueError, AttributeError):
        return False
