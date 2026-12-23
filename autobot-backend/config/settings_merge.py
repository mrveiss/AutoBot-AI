# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Save only what this process changed, so a stale copy cannot undo another process's change.

Every process holds a whole copy of the settings and writes all of it back. ``merge_external`` is a
three-way merge run under the file lock: what the file gained or lost since this copy was loaded is
applied to the copy, except where this process changed the value itself.
"""

import json
import logging  # stdlib: config is on the logging-manager init path (GH#7765)
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple

logger = logging.getLogger(__name__)

_MISSING = object()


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


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def merge_external(
    ours: Dict[str, Any],
    loaded: Dict[str, Any],
    before: Dict[str, Any],
    now: Dict[str, Any],
    kept: Set[Tuple[str, ...]],
    path: Tuple[str, ...] = (),
) -> None:
    """Apply to ``ours`` what changed in the file between ``before`` and ``now``.

    ``loaded`` is what ``ours`` held when the file read as ``before``: a value that differs from it was
    changed here and stays. ``kept`` names paths this process set explicitly, which stay even when the
    value set equals the one loaded. Lists are replaced whole.
    """
    for key in set(before) | set(now):
        old, new, here = before.get(key, _MISSING), now.get(key, _MISSING), (*path, key)
        if old == new or here in kept:
            continue
        mine = ours.get(key, _MISSING)
        if isinstance(new, dict) and isinstance(mine, dict):
            merge_external(mine, _as_dict(loaded.get(key)), _as_dict(old), new, kept, here)
        elif mine == loaded.get(key, _MISSING):
            if new is _MISSING:
                ours.pop(key, None)
            else:
                ours[key] = deepcopy(new)
