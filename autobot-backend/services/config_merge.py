# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Merge a settings save into the persisted config instead of overwriting it (#19802)."""

from pathlib import Path
from typing import Any, Callable, Dict, Optional

import yaml

from config import config_manager
from config.loader import deep_merge
from config.settings_merge import merge_into_settings_file

#: Keys under an ``ollama`` section whose value the settings view resolves from the environment and defaults.
_ADDRESS_KEYS = frozenset({"endpoint", "host"})


def _load_persisted_raw() -> Dict[str, Any]:
    """Read config.yaml as stored on disk: no defaults, no environment overlay."""
    path = config_manager.base_config_file
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is not None and not isinstance(raw, dict):
        raise ValueError(f"Persisted config at {path.name} is not a mapping ({type(raw).__name__}); refusing to merge")
    return raw or {}


def _restore_unedited(incoming: Dict[str, Any], view: Any, stored: Any, section: str = "") -> Dict[str, Any]:
    """*incoming* with each Ollama address equal to the one in *view* put back to what *stored* holds."""
    result = dict(incoming)
    for key, value in incoming.items():
        seen = view.get(key) if isinstance(view, dict) else None
        kept = stored.get(key) if isinstance(stored, dict) else None
        if isinstance(value, dict):
            result[key] = _restore_unedited(value, seen, kept, key)
        elif section == "ollama" and key in _ADDRESS_KEYS and value == seen:
            if kept is None:
                del result[key]
            else:
                result[key] = kept
    return result


def keep_unedited_addresses(
    payload: Dict[str, Any], read_view: Callable[[], Dict[str, Any]], stored: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Stop a settings round trip storing a resolved Ollama address as if a person had set it (#18357).

    An address the payload only echoes from the view is replaced by the persisted value, or dropped when there is
    none; *stored* defaults to ``config.yaml`` as on disk.
    """
    backend = payload.get("backend")
    if not isinstance(backend, dict) or not isinstance(backend.get("llm"), dict):
        return payload
    view = (read_view().get("backend") or {}).get("llm")
    persisted = _load_persisted_raw() if stored is None else stored
    llm = _restore_unedited(backend["llm"], view, (persisted.get("backend") or {}).get("llm"))
    return {**payload, "backend": {**backend, "llm": llm}}


def read_fresh(service: Any) -> Dict[str, Any]:
    """The settings view of the files as they are now: another worker's save is not in this process's cache.

    *service* is ``ConfigService``. BLOCKING; a file that cannot be loaded is refused first (#23738).
    """
    service.prepare_yaml_write()
    config_manager.reload()
    service.clear_cache()
    return service.get_full_config()


def merge_sync_into_settings(path: Path, changes: Dict[str, Any], service: Any) -> None:
    """Merge a settings sync into ``settings.json``, without the addresses it only echoes from the view. BLOCKING."""
    merge_into_settings_file(path, keep_unedited_addresses(changes, lambda: read_fresh(service), stored={}))


def merge_into_persisted(incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Return the persisted config with ``incoming`` merged on top (incoming wins).

    Keys the payload omits keep their stored value, so a partial PUT never wipes them. A
    missing or empty config file yields the payload unchanged; a non-mapping root raises ValueError.
    The caller holds the write lock.
    """
    return deep_merge(_load_persisted_raw(), incoming)
