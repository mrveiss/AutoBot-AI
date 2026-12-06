# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Merge a settings save into the persisted config instead of overwriting it (#19802)."""

from typing import Any, Dict

import yaml

from autobot_shared.logging_manager import get_logger
from config import config_manager
from config.loader import deep_merge

logger = get_logger(__name__)


def _load_persisted_raw() -> Dict[str, Any]:
    """Read config.yaml as stored on disk: no defaults, no environment overlay."""
    path = config_manager.base_config_file
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is not None and not isinstance(raw, dict):
        logger.warning("Persisted config is not a mapping; saving the payload as-is")
        return {}
    return raw or {}


def merge_into_persisted(incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Return the persisted config with ``incoming`` merged on top (incoming wins).

    Keys the payload omits keep their stored value, so a partial PUT never wipes them. A
    missing or empty config file yields the payload unchanged. The caller holds the write lock.
    """
    return deep_merge(_load_persisted_raw(), incoming)
