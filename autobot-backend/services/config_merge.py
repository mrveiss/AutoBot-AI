# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Merge a settings save into the persisted config instead of overwriting it (#19802)."""

from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Tuple

import yaml

from autobot_shared.generated_file_output import exclusive_file_lock
from config import config_manager
from config.config_masks import restore_masks
from config.config_removal import (
    KeyPath,
    drop_config_path,
    refuse_credential_loss,
    refuse_dropped_mappings,
    refuse_unknown_paths,
)
from config.loader import deep_merge, require_loadable, unshared
from config.settings_merge import apply_changes, edited_only, merge_into_settings_file


def _load_persisted_raw() -> Dict[str, Any]:
    """Read config.yaml as stored on disk: no defaults, no environment overlay."""
    path = config_manager.base_config_file
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is not None and not isinstance(raw, dict):
        raise ValueError(f"Persisted config at {path.name} is not a mapping ({type(raw).__name__}); refusing to merge")
    return unshared(raw or {})  # an edit at one key must not reach another through a YAML alias


def read_fresh(service: Any, read: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """*read* over the files as they are now: another worker's save is not in this process's cache.

    *service* is ``ConfigService``. BLOCKING; a file that cannot be loaded is refused first (#23738).
    """
    service.prepare_yaml_write()
    config_manager.reload()
    service.clear_cache()
    return read()


def full_view(service: Any) -> Dict[str, Any]:
    """Everything a full-config client may echo: the merged configuration, under the settings view of it."""
    view = read_fresh(service, service.get_full_config)
    return deep_merge(config_manager.to_dict(), view)


def edited_payload(
    payload: Dict[str, Any], service: Any, merge: bool, chosen: Iterable[Tuple[str, ...]] = ()
) -> Dict[str, Any]:
    """What a full-config save is to store (#23716). Call under the file lock.

    A merged save puts echoed masks back and keeps only what was edited, both against one fresh view; a replacing
    save (rollback) already holds the file's content.
    """
    if not merge:
        return payload
    view = full_view(service)
    return edited_only(restore_masks(payload, view), view, chosen)


def changed_values(submitted: Dict[str, Any], view: Dict[str, Any]) -> Dict[str, Any]:
    """The entries of a flat section that differ from *view*; a number sent back as text is not a change."""
    return {
        key: value
        for key, value in submitted.items()
        if key not in view or (value != view[key] and str(value) != str(view[key]))
    }


def with_section_edits(
    section: str, submitted: Dict[str, Any], view: Dict[str, Any], remove: Iterable[KeyPath] = ()
) -> Dict[str, Any]:
    """The persisted config with *section* changed as *submitted*, merged over *view*, changes it (#23908).

    A key *submitted* leaves out stays; only the paths in *remove* go. A change that loses a stored credential
    is refused.
    """
    content = _load_persisted_raw()
    held = content.get(section) if isinstance(content.get(section), dict) else {}
    before = deepcopy(held)
    refuse_unknown_paths(before, remove)
    apply_changes(held, view, deep_merge(view, restore_masks(submitted, view)), set())
    for path in remove:
        drop_config_path(held, path)
    refuse_credential_loss(before, held, section)
    refuse_dropped_mappings(before, held, section)
    content[section] = held
    return content


def apply_task_transport(current_config: Dict[str, Any], config_data: Dict[str, Any]) -> None:
    """Put the Redis task transport fields of *config_data* into *current_config*."""
    transport = current_config.setdefault("task_transport", {})
    if "type" in config_data:
        transport["type"] = config_data["type"]

    redis_config = transport.setdefault("redis", {})
    if "host" in config_data:
        redis_config["host"] = config_data["host"]
    if "port" in config_data:
        redis_config["port"] = int(config_data["port"])
    if "channels" in config_data:
        redis_config["channels"] = config_data["channels"]
    if "priority" in config_data:
        redis_config["priority"] = int(config_data["priority"])


def merge_sync_into_settings(path: Path, changes: Dict[str, Any], service: Any) -> None:
    """Merge what a settings sync edits into ``settings.json``; echoes and masked values are not stored. BLOCKING."""
    with exclusive_file_lock(config_manager.base_config_file):  # before the settings lock, as every writer takes it
        view = full_view(service)
        edits = edited_only(restore_masks(changes, view), view)
        with exclusive_file_lock(path):  # re-entrant: the merge below takes it again
            held = require_loadable(path)
            base = require_loadable(config_manager.base_config_file)  # the drop is judged in effect, over config.yaml
            refuse_dropped_mappings(deep_merge(base, held), deep_merge(base, deep_merge(held, edits)))
            merge_into_settings_file(path, edits, base_file=config_manager.base_config_file)


def merge_into_persisted(incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Return the persisted config with ``incoming`` merged on top (incoming wins).

    Keys the payload omits keep their stored value, so a partial PUT never wipes them. A
    missing or empty config file yields the payload unchanged; a non-mapping root raises ValueError.
    The caller holds the write lock.
    """
    return deep_merge(_load_persisted_raw(), incoming)


def merged_keeping_credentials(incoming: Dict[str, Any], remove: Iterable[KeyPath] = ()) -> Dict[str, Any]:
    """:func:`merge_into_persisted` without the *remove* paths (#23146), refused when it loses a credential (#23908)."""
    held = merge_into_persisted({})
    refuse_unknown_paths(held, remove)
    merged = merge_into_persisted(incoming)
    for path in remove:
        drop_config_path(merged, path)
    refuse_credential_loss(held, merged)
    refuse_dropped_mappings(held, merged)
    return merged
