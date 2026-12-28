# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
A speech provider choice kept in the shared settings file (#18233, #23708).

The backend workers and the Celery worker read the same file, and it is read from disk on every call, so a
choice saved by one process holds in every other at once and survives a restart. What an unreadable file
means is the caller's to say, and it must never mean "some other provider".
"""

import json
from pathlib import Path
from typing import Optional

import yaml

from services.config_write_lock import locked_config_write


class SavedChoiceUnreadable(Exception):
    """The settings file could not be read, so what was chosen is unknown."""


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
