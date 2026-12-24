# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Write only what changed into settings.json, keeping everything else the file holds (#18233).

A process's in-memory configuration is config.yaml, defaults, settings.json and the environment merged,
and it can be older than the file. Writing it back whole would undo another process's change and put
environment-supplied secrets on disk. So a write starts from the file and applies only the paths that
were set or changed.
"""

import json
import logging  # stdlib: config is on the logging-manager init path (GH#7765)
import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from config.loader import deep_merge

logger = logging.getLogger(__name__)

_MISSING = object()

#: Mode of a settings file created here: it can hold values only its owner may read.
_NEW_SETTINGS_MODE = 0o600


def read_saved_settings(path: Path) -> Optional[Dict[str, Any]]:
    """The settings file as it is now: ``{}`` when there is none, None when it cannot be read."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Could not read the saved settings: %s", exc)
        return None
    return data if isinstance(data, dict) else None


def _persisted(path: Path) -> Dict[str, Any]:
    """:func:`read_saved_settings` for a write: an unreadable file is never overwritten."""
    saved = read_saved_settings(path)
    if saved is None:
        raise ValueError(f"{path.name} cannot be read, so it is left as it is")
    return saved


def _write_settings(path: Path, data: Dict[str, Any]) -> None:
    """Replace the settings file: a new one is owner-only, an existing one keeps its mode."""
    if not path.exists():
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _NEW_SETTINGS_MODE)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write("{}")  # valid on its own, should the write below fail
    write_atomically(path, json.dumps(data, indent=2, ensure_ascii=False))


def apply_changes(
    saved: Dict[str, Any],
    loaded: Dict[str, Any],
    ours: Dict[str, Any],
    set_paths: Set[Tuple[str, ...]],
    path: Tuple[str, ...] = (),
) -> None:
    """Apply to ``saved`` what this process set or changed: ``ours`` against what it ``loaded``.

    ``set_paths`` names the paths set explicitly, written even when the value equals the one loaded.
    A dict is compared key by key, so an unchanged value inside a dict that was set (one the environment
    supplied, say) is not written. Lists are replaced whole.
    """
    for key in set(loaded) | set(ours):
        old, new, here = loaded.get(key, _MISSING), ours.get(key, _MISSING), (*path, key)
        if new is _MISSING:
            saved.pop(key, None)
        elif isinstance(new, dict) and (old is _MISSING or isinstance(old, dict)):
            child = saved.get(key) if isinstance(saved.get(key), dict) else {}
            apply_changes(child, {} if old is _MISSING else old, new, set_paths, here)
            if child or isinstance(saved.get(key), dict) or here in set_paths:
                saved[key] = child
        elif here in set_paths or new != old:
            saved[key] = deepcopy(new)


def save_changes(path: Path, loaded: Dict[str, Any], ours: Dict[str, Any], set_paths: Set[Tuple[str, ...]]) -> None:
    """Write this process's changes into the settings file. Call under the file lock."""
    saved = _persisted(path)
    changed = {key: value for key, value in ours.items() if key != "prompts"}  # prompts live in prompts/
    apply_changes(saved, {key: value for key, value in loaded.items() if key != "prompts"}, changed, set_paths)
    _write_settings(path, saved)


def merge_into_settings_file(path: Path, changes: Dict[str, Any]) -> None:
    """Deep-merge *changes* into the settings file under its lock. BLOCKING."""
    with exclusive_file_lock(path):
        _write_settings(path, deep_merge(_persisted(path), changes))
