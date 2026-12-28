# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Write only what changed into a config file, keeping everything else the file holds (#18233, #23716).

A process's in-memory configuration is config.yaml, defaults, settings.json and the environment merged,
and it can be older than the file. Writing it back whole would undo another process's change and put
environment-supplied secrets on disk. So a write starts from the file and applies only the paths that
were set or changed.
"""

import json
import logging  # stdlib: config is on the logging-manager init path (GH#7765)
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Iterable, Set, Tuple

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from autobot_shared.secret_file import write_private_file
from config.config_masks import restore_masks
from config.config_removal import refuse_credential_loss
from config.loader import deep_merge, require_loadable

logger = logging.getLogger(__name__)

_MISSING = object()


def _write_settings(path: Path, data: Dict[str, Any]) -> None:
    """Replace the settings file atomically: a new one is owner-only, an existing one keeps its mode."""
    write = write_atomically if path.exists() else write_private_file
    write(path, json.dumps(data, indent=2, ensure_ascii=False))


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
            # a section that is new and empty was added as such; one that only echoes what was loaded was not
            if child or old is _MISSING or isinstance(saved.get(key), dict) or here in set_paths:
                saved[key] = child
        elif here in set_paths or new != old:
            saved[key] = deepcopy(new)


def _at(config: Any, path: Tuple[str, ...]) -> Any:
    """The value at *path*, or ``_MISSING``."""
    for key in path:
        if not isinstance(config, dict) or key not in config:
            return _MISSING
        config = config[key]
    return config


def _replacement(new: Dict[str, Any], shown: Any, held: Any) -> Dict[str, Any]:
    """*new* as the file is to hold it: a key it leaves out goes, an echo of *shown* keeps what the file *held*.

    So a value that only the environment, a default or another file supplies is not copied in.
    """
    shown = shown if isinstance(shown, dict) else {}
    held = held if isinstance(held, dict) else {}
    result: Dict[str, Any] = {}
    for key, value in new.items():
        if key in shown and value == shown[key]:
            if key in held:
                result[key] = held[key]
        elif isinstance(value, dict) and isinstance(shown.get(key), dict):
            result[key] = _replacement(value, shown[key], held.get(key))
        else:
            result[key] = deepcopy(value)
    return result


def replace_chosen(
    saved: Dict[str, Any], held: Dict[str, Any], data: Dict[str, Any], view: Dict[str, Any], path: Tuple[str, ...]
) -> None:
    """Make ``saved`` hold what *data* has at *path*, which was set by name: a replacement, not a merge (#23716).

    *held* is the file as it was and *view* what a read showed. A mask is put back from *view*, or the save is
    refused; where that leaves the value as shown, the file keeps what it held.
    """
    new, shown, kept, leaf = _at(data, path), _at(view, path), _at(held, path), path[-1]
    if new is _MISSING:
        return
    value = restore_masks({leaf: new}, {} if shown is _MISSING else {leaf: shown})[leaf]
    if isinstance(value, dict):
        value = _replacement(value, shown, kept)
    elif value != new and value == shown:
        value = kept  # a mask sent back as it was shown: not a new value
    for key in path[:-1]:
        saved = saved.setdefault(key, {})
    if value is _MISSING:
        saved.pop(leaf, None)
    else:
        saved[leaf] = value


def file_with_changes(
    path: Path, loaded: Dict[str, Any], ours: Dict[str, Any], set_paths: Set[Tuple[str, ...]]
) -> Dict[str, Any]:
    """What *path* (JSON or YAML) holds now, with this process's changes applied. Call under the file lock."""
    saved = require_loadable(path)
    changed = {key: value for key, value in ours.items() if key != "prompts"}  # prompts live in prompts/
    apply_changes(saved, {key: value for key, value in loaded.items() if key != "prompts"}, changed, set_paths)
    return saved


def refuse_yaml_credential_loss(path: Path, content: Dict[str, Any]) -> None:
    """Refuse a config.yaml write that drops or empties a credential the file holds (#17038).

    ``prompts`` live in ``prompts/``, so a save that strips them loses nothing. A file that cannot be loaded is
    refused by :func:`require_loadable`: what it holds cannot be told.
    """
    held = require_loadable(path)
    refuse_credential_loss(
        {key: value for key, value in held.items() if key != "prompts"},
        {key: value for key, value in content.items() if key != "prompts"},
    )


def refuse_settings_credential_loss(base_file: Path, held: Dict[str, Any], after: Dict[str, Any]) -> None:
    """Refuse a settings.json change that drops or empties a credential, in the file or in effect over *base_file*.

    The second catches ``""`` written over a credential only config.yaml stores (#17038). A missing config.yaml
    stores nothing; one that cannot be loaded raises ``ConfigFileUnloadableError``, since nothing can be told.
    """
    refuse_credential_loss(held, after)
    base = require_loadable(base_file)
    refuse_credential_loss(deep_merge(base, held), deep_merge(base, after))


def save_changes(
    path: Path,
    loaded: Dict[str, Any],
    ours: Dict[str, Any],
    set_paths: Set[Tuple[str, ...]],
    base_file: Path | None = None,
    *,
    approved_removal: bool = False,
) -> None:
    """Write this process's changes into the settings file. Call under the file lock.

    A change that loses a credential, in the file or in effect over *base_file* (config.yaml beside it by
    default), is refused and nothing is written. Only the approved removal of stored copies passes
    ``approved_removal``.
    """
    content = file_with_changes(path, loaded, ours, set_paths)
    if not approved_removal:
        base_file = base_file or path.with_name("config.yaml")
        refuse_settings_credential_loss(base_file, require_loadable(path), content)
    _write_settings(path, content)


def leaf_paths(changes: Dict[str, Any], prefix: Tuple[str, ...] = ()) -> Set[Tuple[str, ...]]:
    """The path of every leaf of *changes*, under *prefix*: what a person chose, one value at a time."""
    paths: Set[Tuple[str, ...]] = set()
    for key, value in changes.items():
        if isinstance(value, dict) and value:
            paths |= leaf_paths(value, (*prefix, key))
        else:
            paths.add((*prefix, key))
    return paths


def edited_only(
    submitted: Dict[str, Any], view: Dict[str, Any], chosen: Iterable[Tuple[str, ...]] = ()
) -> Dict[str, Any]:
    """The values of *submitted* that differ from *view*, plus those at the *chosen* paths.

    A client sends a section back whole; what it only echoes was not set by anybody and is not to be stored.
    """
    edits: Dict[str, Any] = {}
    apply_changes(edits, view, deep_merge(view, submitted), set(chosen))
    return edits


def merge_into_settings_file(path: Path, changes: Dict[str, Any], base_file: Path | None = None) -> None:
    """Deep-merge *changes* into the settings file under its lock. BLOCKING.

    Refused when it would lose a credential, as :func:`save_changes` is.
    """
    with exclusive_file_lock(path):
        held = require_loadable(path)
        content = deep_merge(held, changes)
        refuse_settings_credential_loss(base_file or path.with_name("config.yaml"), held, content)
        _write_settings(path, content)
