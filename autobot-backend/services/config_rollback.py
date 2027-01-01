# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Apply a stored config snapshot to the live config store (#18478).

``ConfigRevisionService.rollback_to_revision`` calls :func:`apply_snapshot`
before it records a rollback row, so a failed apply leaves no row. Stored
snapshots are redacted, so any placeholder value keeps the current live value
instead of overwriting a secret.
"""

import copy
from typing import Any, Dict

from autobot_shared.generated_file_output import exclusive_file_lock
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_nested
from config.config_masks import is_placeholder, keep_live_secrets, refuse_masked
from config.config_removal import drop_config_path, has_path, refuse_credential_loss
from config.settings_merge import edited_only
from services import config_merge
from services.config_merge import full_view, merge_into_persisted, read_fresh
from services.config_service import ConfigService
from services.config_write_lock import CONFIG_WRITE_LOCK

logger = get_logger(__name__)

_FULL_CONFIG_IDS = frozenset({"settings", "config", "hardware_priority", "telemetry_settings"})
_AGENT_FIELDS = ("model", "provider", "enabled")
_ABSENT = object()


class UnsupportedRollbackTarget(Exception):
    """The entity type/id has no live config writer to roll back to (#18478)."""


def _apply_agent(agent_id: str, snapshot: Dict[str, Any]) -> None:
    """Write the snapshotted agent fields and save, as one transaction: a failed write leaves none of them (#23721)."""
    from api.agent_config import DEFAULT_AGENT_CONFIGS
    from config import config_manager

    if agent_id not in DEFAULT_AGENT_CONFIGS:
        raise UnsupportedRollbackTarget(f"unknown agent '{agent_id}'")
    paths = {
        f"agents.{agent_id}.{f}": snapshot[f]
        for f in _AGENT_FIELDS
        if f in snapshot and snapshot[f] is not None and not is_placeholder(snapshot[f])
    }
    with config_manager.settings_write():
        for path, value in paths.items():
            config_manager.set_nested(path, value)
        config_manager.save_settings()
    ConfigService.clear_cache()


def _leaf_delta(after: Dict[str, Any], before: Dict[str, Any] | None, path: tuple = ()):
    """Leaf-level difference between a revision's snapshots.

    Returns ``(changes, deleted)``: *changes* is a nested dict holding only the
    leaves the revision set or changed; *deleted* lists the key paths present in
    *before* and absent from *after*. The writers that record ``system``
    revisions replace their section whole, so an absent key really was deleted.
    With no *before*, everything in *after* counts as changed and nothing as deleted.
    A value that is *before* as a page showed it (masked) was not changed (#23716).

    Intended ("restore the revision's state"): a key in *before* and absent from
    *after* is deleted on rollback even if it was re-added later, and a subtree
    *after* lacks is dropped whole, including children added to it later.
    """
    if before is None:
        return dict(after), []
    changes: Dict[str, Any] = {}
    deleted: list = [path + (k,) for k in before if k not in after]
    for key, value in after.items():
        old = before.get(key, _ABSENT)
        if isinstance(value, dict) and isinstance(old, dict):
            sub, sub_deleted = _leaf_delta(value, old, path + (key,))
            deleted += sub_deleted
            if sub:
                changes[key] = sub
        elif old is _ABSENT or (old != value and value != redact_nested(old, name=str(key))):
            changes[key] = value
    return changes, deleted


def _merged_live(live: Dict[str, Any], snapshot: Dict[str, Any], before: Dict[str, Any] | None):
    """The live config with only this revision's leaf changes applied and its deletions removed, and those deletions."""
    from config.loader import deep_merge

    changes, deleted = _leaf_delta(snapshot, before)
    changes = keep_live_secrets(changes, live)
    refuse_masked(changes, live)
    merged = deep_merge(copy.deepcopy(live), changes)
    for path in deleted:
        drop_config_path(merged, path)
    return merged, deleted


def _rolled_back(view: Dict[str, Any], snapshot: Dict[str, Any], before: Dict[str, Any] | None):
    """What ``config.yaml`` holds now, with the revision's values that differ from *view* and its deletions.

    Nothing else of the view is written: it carries environment and default values (#23716).
    """
    changes, deleted = _leaf_delta(snapshot, before)
    changes = keep_live_secrets(changes, view)
    refuse_masked(changes, view)
    held = copy.deepcopy(merge_into_persisted({}))
    content = merge_into_persisted(edited_only(changes, view))
    for path in deleted:
        drop_config_path(content, path)
    refuse_credential_loss(held, content)  # a rollback is not an approval to remove one (#23908)
    return content


def _apply_system(entity_id: str, snapshot: Dict[str, Any], before: Dict[str, Any] | None) -> None:
    """Merge a system snapshot's leaf delta into the LIVE config; never overwrite it whole."""
    if entity_id == "backend":
        with exclusive_file_lock(config_merge.config_manager.base_config_file):  # read and written under one hold
            live = read_fresh(ConfigService, ConfigService.get_backend_settings)
            merged, deleted = _merged_live(live, snapshot, before)
            stored = merge_into_persisted({}).get("backend") or {}  # the view also has keys the file does not
            ConfigService.update_backend_settings(merged, remove=[path for path in deleted if has_path(stored, path)])
    elif entity_id in _FULL_CONFIG_IDS:
        # merge=False: a deleted key must leave the file, which a merged save would restore from disk
        with exclusive_file_lock(config_merge.config_manager.base_config_file):
            content = _rolled_back(full_view(ConfigService), snapshot, before)
            ConfigService.save_full_config(content, merge=False)
    else:
        raise UnsupportedRollbackTarget(f"no live config writer for system/{entity_id}")
    ConfigService.clear_cache()


def apply_snapshot(
    entity_type: str,
    entity_id: str,
    snapshot: Dict[str, Any],
    before: Dict[str, Any] | None = None,
) -> None:
    """Restore *snapshot* to the live config for the entity, or raise (#18478)."""
    if entity_type == "agent":
        _apply_agent(entity_id, snapshot)
    elif entity_type == "system":
        _apply_system(entity_id, snapshot, before)
    else:
        raise UnsupportedRollbackTarget(f"unsupported entity type '{entity_type}'")
    logger.info("Applied config snapshot to live %s/%s", entity_type, entity_id)


def _read_live(entity_type: str, entity_id: str) -> Dict[str, Any]:
    """Copy of the live state a revision of this entity describes."""
    if entity_type == "agent":
        from config import config_manager

        out = {f: config_manager.get_nested(f"agents.{entity_id}.{f}", None) for f in _AGENT_FIELDS}
        return {k: v for k, v in out.items() if v is not None}
    if entity_id == "backend":
        return copy.deepcopy(ConfigService.get_backend_settings())
    return copy.deepcopy(ConfigService.get_full_config())


def rollback_locked(
    entity_type: str,
    entity_id: str,
    snapshot: Dict[str, Any],
    before: Dict[str, Any] | None = None,
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Apply a snapshot and return the live (before, after) read under one lock (#18478).

    Synchronous: run it via ``asyncio.to_thread``; the threading lock is never
    held across an await. A concurrent settings save cannot land between the
    reads and the write, so the audit row matches what was applied.
    """
    with CONFIG_WRITE_LOCK:
        live_before = _read_live(entity_type, entity_id)
        apply_snapshot(entity_type, entity_id, snapshot, before)
        return live_before, _read_live(entity_type, entity_id)
