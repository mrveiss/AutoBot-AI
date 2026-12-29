# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stored copies, in config.yaml and settings.json, of secrets the environment supplies (#23716, #17038).

A key is looked at only where the environment setting itself fills it: the paths of
``config.loader.ENV_VAR_MAPPINGS`` and the credential keys the default config takes from the environment. A copy is
a stored value there that equals what the environment fills in, or a URL there carrying that password, and only where
the value in effect after removing it is still the environment's: an older value in another layer must not take over.
An empty setting fills nothing.

Not covered: the same value under any other key, and a value that is not exactly what the environment supplies.

What leaves this module names a file and a key, never a value. Every function here is BLOCKING.
:func:`remove_copies` is for the approved action only.
"""

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Set, Tuple
from urllib.parse import unquote, urlsplit

import yaml
from pydantic import BaseModel

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from autobot_shared.secret_redaction import is_credential_entry
from autobot_shared.security.constant_time import secure_compare
from autobot_shared.ssot_config import get_config
from config import config_manager
from config.config_removal import KeyPath, drop_config_path, has_path
from config.defaults import get_default_config
from config.loader import apply_env_overrides, deep_merge, merge_layers, require_loadable
from config.settings_merge import file_with_changes, save_changes
from services.config_service import ConfigService
from services.config_write_lock import CONFIG_WRITE_LOCK

#: What a response and an approval say about what was looked at.
SCOPE_NOTE = (
    "Only keys that the environment setting itself fills are checked. The same value stored under any other key "
    "is neither listed nor removed."
)


@dataclass(frozen=True, order=True)
class EnvSecretCopy:
    """One stored copy: the file's name and the dotted key."""

    file: str
    key: str


class PartialRemoval(RuntimeError):
    """A removal that failed after changing something. ``removed`` names what is already gone, ``reason`` why."""

    def __init__(self, removed: List[EnvSecretCopy], reason: str = "partial") -> None:
        super().__init__("the removal did not finish cleanly; the audit row names what was already removed")
        self.removed = removed
        self.reason = reason


def _supplied_secrets(model: BaseModel) -> Iterator[str]:
    """Every set credential that was supplied to *model* or a section of it, defaults excluded."""
    for name in type(model).model_fields:
        value = getattr(model, name)
        if isinstance(value, BaseModel):
            yield from _supplied_secrets(value)
        elif name in model.model_fields_set and isinstance(value, str) and value and is_credential_entry(name, value):
            yield value


def _leaves(node: Dict[str, Any], path: KeyPath = ()) -> Iterator[Tuple[KeyPath, Any]]:
    for key, value in node.items():
        if isinstance(value, dict):
            yield from _leaves(value, (*path, str(key)))
        else:
            yield (*path, str(key)), value


def _url_password(value: Any) -> str:
    """The password a URL carries, or ``""``."""
    if not isinstance(value, str) or "://" not in value:
        return ""
    try:
        return unquote(urlsplit(value).password or "")
    except ValueError:
        return ""


def _secret_in(filled: str) -> str:
    """The secret a fill carries: a URL's password, else the value itself; ``""`` when it carries none."""
    return _url_password(filled) if "://" in filled else filled


def _environment_fills() -> Dict[KeyPath, str]:
    """Key path -> the secret the environment fills in there. Never log or return the values."""
    supplied: FrozenSet[str] = frozenset(_supplied_secrets(get_config()))
    fills = {
        path: str(value)
        for path, value in _leaves(get_default_config())
        if isinstance(value, str) and value in supplied and is_credential_entry(path[-1], value)
    }
    for path, value in _leaves(apply_env_overrides({})):  # a mapped variable wins over the default
        fills.pop(path, None)
        if not isinstance(value, bool) and (_url_password(value) or is_credential_entry(path[-1], value)):
            fills[path] = str(value)
    return {path: filled for path, filled in fills.items() if _secret_in(filled)}


def _is_copy(stored: Any, filled: str) -> bool:
    """Whether *stored* is the secret *filled* in by the environment, whole or as a URL's password."""
    if not isinstance(stored, (str, int)) or isinstance(stored, bool):
        return False
    secret = _secret_in(filled)
    if not secret:  # nothing is supplied, so nothing stored is a copy of it
        return False
    return str(stored) == filled or secure_compare(_url_password(stored), secret)


def _copies_in(data: Dict[str, Any], fills: Dict[KeyPath, str]) -> List[KeyPath]:
    """The paths of *data* that hold a copy."""
    held = dict(_leaves(data))
    return [path for path, filled in fills.items() if path in held and _is_copy(held[path], filled)]


def _finding(file: Path, path: KeyPath) -> EnvSecretCopy:
    return EnvSecretCopy(file.name, ".".join(path))


def _config_files() -> Tuple[Path, Path]:
    return config_manager.base_config_file, config_manager.settings_file


def _without(data: Dict[str, Any], paths: List[KeyPath]) -> Dict[str, Any]:
    """A copy of *data* with *paths* removed."""
    pruned = deepcopy(data)
    for path in paths:
        if has_path(pruned, path):
            drop_config_path(pruned, path)
    return pruned


def _load_both() -> Dict[Path, Dict[str, Any]]:
    """config.yaml then settings.json as stored; a file that cannot be loaded is refused."""
    return {file: require_loadable(file) for file in _config_files()}


def _removable(
    stored: Dict[Path, Dict[str, Any]], approved: Set[EnvSecretCopy] | None = None
) -> Dict[Path, List[KeyPath]]:
    """Per file, the copies (of the *approved* ones, when given) whose removal leaves the environment's in effect."""
    fills = _environment_fills()
    chosen = {
        file: [p for p in _copies_in(data, fills) if approved is None or _finding(file, p) in approved]
        for file, data in stored.items()
    }
    yaml_left, settings_left = (_without(data, chosen[file]) for file, data in stored.items())
    after = dict(_leaves(merge_layers(deep_merge(get_default_config(), yaml_left), settings_left)))
    return {file: [p for p in paths if str(after.get(p, "")) == fills[p]] for file, paths in chosen.items()}


def find_copies() -> List[EnvSecretCopy]:
    """Every removable stored copy of an environment-supplied secret. Reads both files, changes nothing."""
    return sorted(_finding(file, path) for file, paths in _removable(_load_both()).items() for path in paths)


def _write(file: Path, data: Dict[str, Any], paths: List[KeyPath]) -> None:
    """Write *file* without *paths*, through the config merge writers. Call under the lock."""
    pruned = _without(data, paths)
    content = file_with_changes(file, data, pruned, set())
    kept = {path: value for path, value in _leaves(data) if path not in paths}
    if dict(_leaves(content)) != kept:
        raise RuntimeError(f"writing {file.name} would change more than the approved keys; it was not written")
    if file == config_manager.settings_file:
        save_changes(file, data, pruned, set(), approved_removal=True)
    else:
        write_atomically(file, yaml.dump(content, default_flow_style=False, indent=2))


def _remove_locked(approved: Set[EnvSecretCopy]) -> List[EnvSecretCopy]:
    """Load and check both files, then write those that hold an approved copy."""
    stored = _load_both()  # both are loaded before either is written
    plan = [(file, stored[file], paths) for file, paths in _removable(stored, approved).items()]
    removed: List[EnvSecretCopy] = []
    for file, data, paths in plan:
        if not paths:
            continue
        try:
            _write(file, data, paths)
        except Exception as exc:
            if removed:
                raise PartialRemoval(sorted(removed)) from exc
            raise
        removed += [_finding(file, path) for path in paths]
    return sorted(removed)


def _reload(removed: List[EnvSecretCopy]) -> None:
    """Drop what memory holds. A failure after a write says what the files no longer hold."""
    try:
        try:
            config_manager.reload()
        finally:
            ConfigService.clear_cache()
    except Exception as exc:
        if removed:
            raise PartialRemoval(removed, "reload_failed") from exc
        raise


def remove_copies(approved: Set[EnvSecretCopy]) -> List[EnvSecretCopy]:
    """Remove the *approved* copies that are still copies; returns what was removed."""
    yaml_file, settings_file = _config_files()
    removed: List[EnvSecretCopy] = []
    # The order every config writer takes them in: write lock, YAML file lock, settings file lock
    with CONFIG_WRITE_LOCK, exclusive_file_lock(yaml_file), exclusive_file_lock(settings_file):
        try:
            removed = _remove_locked(approved)
        except PartialRemoval as exc:
            removed = exc.removed
            raise
        finally:  # whatever happened, memory must not keep what the files no longer hold
            _reload(removed)
    return removed
