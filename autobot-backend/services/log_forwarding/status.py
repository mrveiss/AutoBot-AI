# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the processes tell each other about the destinations, in a file beside the settings (#24415).

The forwarding process writes its counters and each destination's health (``live``); any process writes the result
of a test it ran (``tests``). So an answer says the same whichever worker gives it. The texts in it are the ones a
destination keeps as ``last_error``, which hold neither an address nor an exception's own words.

Every function here blocks: call it in a thread.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from autobot_shared.secret_file import write_private_file
from services.log_forwarding import store


def _file(config_path: Path) -> Path:
    return config_path.with_suffix(".status.json")


def read_status(config_path: Path) -> Dict[str, Any]:
    """The last written status, empty when there is none or it cannot be read."""
    try:
        data = json.loads(_file(config_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update(config_path: Path, change: Callable[[Dict[str, Any]], None]) -> None:
    with store.settings_lock(config_path):
        data = read_status(config_path)
        change(data)
        write_private_file(_file(config_path), json.dumps(data))


def write_live(config_path: Path, live: Dict[str, Any], queue_size: int) -> None:
    """The forwarding process's numbers."""
    _update(config_path, lambda data: data.update(live=live, queue_size=queue_size))


def write_tests(config_path: Path, results: Dict[str, Any]) -> None:
    """The results of tests just run, by destination name."""
    _update(config_path, lambda data: data.setdefault("tests", {}).update(results))


def forget_status(config_path: Path, name: str) -> None:
    """A changed or removed destination: what was known of it no longer holds."""

    def _drop(data: Dict[str, Any]) -> None:
        for part in ("live", "tests"):
            data.get(part, {}).pop(name, None)

    _update(config_path, _drop)


def shown_numbers(live: Optional[Dict[str, Any]], test: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """One destination's numbers: counters from the forwarding process, health from whichever looked last."""
    checked = [seen for seen in (live, test) if seen and seen.get("checked_at")]
    health = max(checked, key=lambda seen: seen["checked_at"]) if checked else {}
    return {
        "healthy": bool(health.get("healthy")),
        "last_error": health.get("last_error"),
        "sent_count": (live or {}).get("sent_count", 0),
        "failed_count": (live or {}).get("failed_count", 0),
    }
