# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Merge a settings save into the persisted config instead of overwriting it (#19802)."""

from typing import Any, Dict

import yaml

from config import config_manager
from config.loader import deep_merge


def _load_persisted_raw() -> Dict[str, Any]:
    """Read config.yaml as stored on disk: no defaults, no environment overlay."""
    path = config_manager.base_config_file
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is not None and not isinstance(raw, dict):
        raise ValueError(f"Persisted config at {path.name} is not a mapping ({type(raw).__name__}); refusing to merge")
    return raw or {}


def merge_into_persisted(incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Return the persisted config with ``incoming`` merged on top (incoming wins).

    Keys the payload omits keep their stored value, so a partial PUT never wipes them. A
    missing or empty config file yields the payload unchanged; a non-mapping root raises ValueError.
    The caller holds the write lock.
    """
    return deep_merge(_load_persisted_raw(), incoming)
